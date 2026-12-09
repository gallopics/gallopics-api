import os
import shutil
import uuid
from pathlib import Path

from fastapi import UploadFile

from app.storage.base import StorageBackend


class LocalStorageBackend(StorageBackend):
    def __init__(self, base_path: str):
        self.base_path = Path(base_path)
        self.base_path.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # Checked by its parts, not resolve(): folders inside may be symlinks to other disks
        relative = Path(key)
        if not key or relative.anchor or ".." in relative.parts:
            raise ValueError(f"Storage key must stay inside the storage folder: {key!r}")
        return self.base_path / relative

    def _full_path(self, key: str) -> Path:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    async def write_upload_file(self, file: UploadFile, key: str) -> str:
        path = self._full_path(key)
        with path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                output.write(chunk)
        return key

    async def generate_presigned_upload_url(self, key: str, content_type: str, expires_in: int = 3600) -> str:
        return f"file://{self._full_path(key)}"

    async def generate_presigned_download_url(self, key: str, expires_in: int = 3600) -> str:
        return f"file://{self._full_path(key)}"

    async def download_to_path(self, key: str, local_path: str) -> None:
        shutil.copy2(str(self._full_path(key)), local_path)

    async def upload_from_path(self, local_path: str, key: str, content_type: str) -> None:
        # Copy next to the target, then swap it in: a file being replaced (e.g. a preview)
        # is never read half-written
        path = self._full_path(key)
        # Short and not based on the name, so a long file name can't push it past the 255-byte limit
        tmp_path = path.with_name(f".tmp-{uuid.uuid4().hex}")
        try:
            shutil.copy2(local_path, tmp_path)
            os.replace(tmp_path, path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    async def delete_object(self, key: str) -> None:
        path = self._full_path(key)
        if path.exists():
            path.unlink()

    async def object_exists(self, key: str) -> bool:
        return self._full_path(key).exists()

    def local_file_path(self, key: str) -> Path | None:
        # Not _full_path: reading must not create folders
        path = self._path(key)
        return path if path.is_file() else None
