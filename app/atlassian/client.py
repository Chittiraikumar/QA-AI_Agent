"""Read-only Atlassian HTTP client.

Only GET is implemented. There is no post/put/delete method, so no agent or service can write to
Jira or Confluence through this class. Downloads are limited to the configured host.
"""
import time
from urllib.parse import urlparse

import httpx

from app.errors import AppError


class ReadOnlyHttp:
    def __init__(self, base_url: str, username: str, token: str, *, transport: httpx.BaseTransport | None = None,
                 max_retries: int = 3, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.host = urlparse(self.base_url).netloc
        self.max_retries = max_retries
        self._client = httpx.Client(
            auth=(username, token) if username else None,
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"Accept": "application/json"},
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _url(self, path_or_url: str) -> str:
        if path_or_url.startswith("http"):
            if urlparse(path_or_url).netloc != self.host:
                raise AppError("ATLASSIAN_HOST_DENIED", "URL is outside the configured Atlassian site", status_code=403)
            return path_or_url
        return self.base_url + (path_or_url if path_or_url.startswith("/") else "/" + path_or_url)

    def _get(self, path_or_url: str, params: dict | None = None) -> httpx.Response:
        if not self.configured:
            raise AppError("ATLASSIAN_NOT_CONFIGURED", "Atlassian URL is not set in .env", status_code=503)
        url = self._url(path_or_url)
        for attempt in range(self.max_retries + 1):
            try:
                r = self._client.get(url, params=params)
            except httpx.HTTPError as e:
                if attempt == self.max_retries:
                    raise AppError("ATLASSIAN_UNREACHABLE", f"Atlassian not reachable: {e}", retryable=True,
                                   status_code=502) from e
                time.sleep(min(2 ** attempt, 8))
                continue
            if r.status_code == 429 and attempt < self.max_retries:
                wait = float(r.headers.get("Retry-After", 2 ** attempt))
                time.sleep(min(wait, 30))
                continue
            break
        if r.status_code in (401, 403):
            raise AppError("ATLASSIAN_AUTH", "Atlassian rejected the credentials or access", status_code=502)
        if r.status_code == 404:
            raise AppError("ATLASSIAN_NOT_FOUND", f"Not found: {url.split('?')[0]}", status_code=404)
        if r.status_code == 429:
            raise AppError("ATLASSIAN_RATE_LIMIT", "Atlassian rate limit reached, try later", retryable=True,
                           status_code=429)
        if r.status_code >= 400:
            raise AppError("ATLASSIAN_ERROR", f"Atlassian returned {r.status_code}", retryable=r.status_code >= 500,
                           status_code=502)
        return r

    def get_json(self, path: str, params: dict | None = None) -> dict:
        return self._get(path, params).json()

    def get_bytes(self, path_or_url: str, max_bytes: int | None = None) -> bytes:
        r = self._get(path_or_url)
        if max_bytes is not None and len(r.content) > max_bytes:
            raise AppError("ATTACHMENT_TOO_LARGE", "File exceeds the configured size limit", status_code=413)
        return r.content
