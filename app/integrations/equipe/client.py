from typing import Any, Optional

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential


def _is_transient(exc: BaseException) -> bool:
    """Worth another try: a network problem, Equipe overloaded or down. Not 404 or other 4xx answers."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


_retry_transient_errors = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception(_is_transient),
)


class EquipeClient:
    def __init__(self, base_url: str, timeout: float = 30.0):
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    @_retry_transient_errors
    async def get_meetings(self, params: Optional[dict] = None) -> list[dict]:
        response = await self._client.get("/meetings/recent", params=params or {})
        response.raise_for_status()
        payload: Any = response.json()
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for key in ("data", "meetings", "results", "items"):
                value = payload.get(key)
                if isinstance(value, list):
                    return value
        return []

    @_retry_transient_errors
    async def get_meeting_results(self, meeting_id: str) -> list[dict]:
        response = await self._client.get(f"/meetings/{meeting_id}/results")
        response.raise_for_status()
        return response.json()

    @_retry_transient_errors
    async def get_meeting_schedule(self, meeting_id: str) -> dict:
        response = await self._client.get(f"/meetings/{meeting_id}/schedule")
        response.raise_for_status()
        payload: Any = response.json()
        return payload if isinstance(payload, dict) else {}

    @_retry_transient_errors
    async def get_class_section(self, class_section_id: str) -> dict:
        response = await self._client.get(f"/class_sections/{class_section_id}")
        response.raise_for_status()
        payload: Any = response.json()
        return payload if isinstance(payload, dict) else {}

    @_retry_transient_errors
    async def get_meeting_horses(self, meeting_id: str) -> list[dict]:
        response = await self._client.get(f"/meetings/{meeting_id}/horses")
        response.raise_for_status()
        payload: Any = response.json()
        return payload if isinstance(payload, list) else []

    async def close(self):
        await self._client.aclose()
