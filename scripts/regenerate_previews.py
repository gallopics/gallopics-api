"""Remake the thumbnail and the watermarked preview of existing photos.

Use it after the watermark or resizing changes (e.g. the bigger name and upright portrait photos).
Only the thumbnail and preview files are rewritten, in place: originals and the database stay as they are.

Run from the API folder, with the same .env as the API:
    python -m scripts.regenerate_previews --dry-run
    python -m scripts.regenerate_previews --event-id <event uuid> --limit 20
    python -m scripts.regenerate_previews --backup-dir /home/gallopics-preview-backup
    python -m scripts.regenerate_previews --after-id <last id it printed>    # go on after a stop
    python -m scripts.regenerate_previews --photo-id <id> --photo-id <id>   # try failed ones again
"""

import argparse
import asyncio
import os
import tempfile
import time
import uuid
from pathlib import Path

from sqlalchemy import func, or_, select

from app.config import get_settings
from app.database import async_session_factory
from app.models.photographer import Photo, Photographer
from app.services.image_processing import DEFAULT_COPYRIGHT_NAME, write_derivatives
from app.storage.base import StorageBackend, get_storage_backend

BATCH_SIZE = 200
PROGRESS_EVERY = 50


def _filtered(query, args):
    if args.event_id:
        query = query.where(Photo.event_id == args.event_id)
    if args.photo_ids:
        query = query.where(Photo.id.in_(args.photo_ids))
    return query


def _photos_query(args):
    query = (
        select(
            Photo.id,
            Photo.storage_key_original,
            Photo.storage_key_preview,
            Photo.storage_key_thumbnail,
            Photographer.display_name,
        )
        .join(Photographer, Photographer.id == Photo.photographer_id)
        .where(
            Photo.storage_key_original.is_not(None),
            Photo.storage_key_preview.is_not(None),
            Photo.storage_key_thumbnail.is_not(None),
        )
        .order_by(Photo.id)
    )
    return _filtered(query, args)


async def _batches(args):
    """Photos in id order, a batch at a time (a short database session per batch)."""
    query = _photos_query(args)
    seen = 0
    last_id = args.after_id
    while args.limit is None or seen < args.limit:
        size = BATCH_SIZE if args.limit is None else min(BATCH_SIZE, args.limit - seen)
        page = query.where(Photo.id > last_id) if last_id else query
        async with async_session_factory() as db:
            rows = (await db.execute(page.limit(size))).all()
        if not rows:
            return
        yield rows
        seen += len(rows)
        last_id = rows[-1].id


async def _count_skipped(args) -> int:
    """Photos without a preview or thumbnail: they need full processing, not this script."""
    query = select(func.count(Photo.id)).where(
        or_(Photo.storage_key_preview.is_(None), Photo.storage_key_thumbnail.is_(None))
    )
    async with async_session_factory() as db:
        return (await db.execute(_filtered(query, args))).scalar_one()


def _derivative_keys(row) -> tuple[str, str]:
    return row.storage_key_thumbnail, row.storage_key_preview


async def _dry_run(storage: StorageBackend, args) -> None:
    count = 0
    current_bytes = 0
    first_id = last_id = None
    async for rows in _batches(args):
        for row in rows:
            count += 1
            first_id = first_id or row.id
            last_id = row.id
            for key in _derivative_keys(row):
                path = storage.local_file_path(key)
                if path is not None:
                    current_bytes += path.stat().st_size
    print(f"Would remake the thumbnail and preview of {count} photos (ids {first_id} to {last_id}).")
    if current_bytes:
        print(f"They take {current_bytes / 1024**2:.0f} MB now (a --backup-dir copy needs the same).")
    skipped = await _count_skipped(args)
    if skipped:
        print(f"Skipped: {skipped} photos have no preview or thumbnail (they need full processing, not this script).")


async def _backup(storage: StorageBackend, key: str, backup_dir: Path) -> None:
    target = backup_dir / key
    if target.exists():
        # Keep the first copy: a second run must not back up an already remade file
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    # Copied under another name first: a copy cut off halfway must not count as the backup
    partial = target.with_name(f".tmp-{uuid.uuid4().hex}")
    try:
        await storage.download_to_path(key, str(partial))
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


async def _remake(storage: StorageBackend, row, tmpdir: str, backup_dir: Path | None) -> None:
    # Read in place when the original is on this disk; copying every original would be a lot of disk writes
    original_path = storage.local_file_path(row.storage_key_original)
    if original_path is None:
        original_path = os.path.join(tmpdir, "original")
        await storage.download_to_path(row.storage_key_original, original_path)
    if backup_dir:
        for key in _derivative_keys(row):
            await _backup(storage, key, backup_dir)
    thumbnail_key, preview_key = _derivative_keys(row)
    await write_derivatives(
        str(original_path),
        tmpdir,
        storage,
        thumbnail_key=thumbnail_key,
        preview_key=preview_key,
        photographer_name=row.display_name or DEFAULT_COPYRIGHT_NAME,
    )


async def _regenerate(storage: StorageBackend, args) -> int:
    done = 0
    failed: list[uuid.UUID] = []
    last_id = None
    started = time.monotonic()
    try:
        async for rows in _batches(args):
            for row in rows:
                try:
                    with tempfile.TemporaryDirectory(prefix="gallopics-preview-") as tmpdir:
                        await _remake(storage, row, tmpdir, args.backup_dir)
                    done += 1
                except Exception as exc:  # one bad file must not stop the run
                    failed.append(row.id)
                    print(f"FAILED {row.id}: {type(exc).__name__}: {exc}")
                last_id = row.id
                handled = done + len(failed)
                if handled % PROGRESS_EVERY == 0:
                    per_photo = (time.monotonic() - started) / handled
                    print(f"{done} done, {len(failed)} failed, {per_photo:.2f} s/photo, last id {last_id}")
    except (KeyboardInterrupt, asyncio.CancelledError):
        print(f"\nStopped. Go on later with: --after-id {last_id}")
        raise
    finally:
        elapsed = time.monotonic() - started
        handled = done + len(failed)
        per_photo = f", {elapsed / handled:.2f} s/photo" if handled else ""
        print(f"Finished: {done} remade, {len(failed)} failed in {elapsed / 60:.1f} min{per_photo}. Last id {last_id}.")
        if failed:
            # --after-id moves past them, so they are retried by id
            print("Try the failed ones again with: " + " ".join(f"--photo-id {photo_id}" for photo_id in failed))
    return 1 if failed else 0


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Remake the thumbnails and previews of existing photos.")
    parser.add_argument("--dry-run", action="store_true", help="Only count what would be remade.")
    parser.add_argument("--event-id", type=uuid.UUID, help="Only photos of this event.")
    parser.add_argument(
        "--photo-id", dest="photo_ids", type=uuid.UUID, action="append", help="Only this photo (repeatable)."
    )
    parser.add_argument("--limit", type=int, help="At most this many photos.")
    parser.add_argument("--after-id", type=uuid.UUID, help="Start after this photo id (to go on after a stop).")
    parser.add_argument("--backup-dir", type=Path, help="Copy the old files here first (kept if already there).")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    return args


async def run(argv=None) -> int:
    args = _parse_args(argv)
    storage = get_storage_backend(get_settings())
    if args.dry_run:
        await _dry_run(storage, args)
        return 0
    return await _regenerate(storage, args)


def main() -> None:
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
