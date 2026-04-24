from __future__ import annotations

import httpx

from app.settings import settings


def make_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.HTTP_TIMEOUT_SECONDS),
        headers={"User-Agent": settings.USER_AGENT},
        follow_redirects=True,
    )

