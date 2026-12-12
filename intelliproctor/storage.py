"""Snapshot storage: a local folder in development, a private Supabase bucket in production.

Keys always look like ``<session-uuid>/<event-uuid>.jpg``; anything else is refused so
a key can never escape the storage root.
"""

from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)

KEY_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
                    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jpg$")


class StorageError(RuntimeError):
    pass


def snapshot_key(session_id: str, event_id: str) -> str:
    key = f"{session_id}/{event_id}.jpg"
    check_key(key)
    return key


def check_key(key: str) -> str:
    if not KEY_RE.match(key or ""):
        raise StorageError(f"invalid storage key: {key!r}")
    return key


class LocalStorage:
    """Stores files under UPLOAD_DIR; the admin snapshot route streams them."""

    kind = "local"

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / check_key(key)).resolve()
        if self.root not in path.parents:
            raise StorageError("key escapes storage root")
        return path

    def save(self, key: str, data: bytes, content_type: str = "image/jpeg") -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def read(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.exists() else None

    def delete_many(self, keys: list[str]) -> int:
        removed = 0
        for key in keys:
            try:
                path = self._path(key)
            except StorageError:
                continue
            if path.exists():
                path.unlink()
                removed += 1
            with contextlib.suppress(OSError):
                path.parent.rmdir()  # drop the session folder once it is empty
        return removed

    def signed_url(self, key: str) -> str | None:
        return None  # served by the authenticated /admin/snapshots route instead


class SupabaseStorage:
    """Private Supabase Storage bucket accessed with the project's secret key.

    New ``sb_secret_...`` keys go in the ``apikey`` header only; legacy ``service_role``
    JWTs also need ``Authorization: Bearer``.
    """

    kind = "supabase"

    def __init__(self, url: str, secret_key: str, bucket: str, ttl: int = 300,
                 http: requests.Session | None = None, timeout: float = 10.0):
        if not url or not secret_key:
            raise StorageError("SUPABASE_URL and SUPABASE_SECRET_KEY are required")
        self.base = f"{url.rstrip('/')}/storage/v1"
        self.bucket = bucket
        self.ttl = ttl
        self.timeout = timeout
        self.http = http or requests.Session()
        self.headers = {"apikey": secret_key}
        if not secret_key.startswith("sb_"):
            self.headers["Authorization"] = f"Bearer {secret_key}"

    def _object_url(self, key: str, prefix: str = "object") -> str:
        return f"{self.base}/{prefix}/{quote(self.bucket)}/{quote(check_key(key))}"

    def _check(self, resp: requests.Response, action: str) -> requests.Response:
        if resp.status_code >= 400:
            raise StorageError(f"supabase {action} failed: {resp.status_code} {resp.text[:200]}")
        return resp

    def save(self, key: str, data: bytes, content_type: str = "image/jpeg") -> None:
        headers = {**self.headers, "Content-Type": content_type, "x-upsert": "true",
                   "Cache-Control": "private, max-age=3600"}
        resp = self.http.post(self._object_url(key), data=data, headers=headers,
                              timeout=self.timeout)
        self._check(resp, "upload")

    def read(self, key: str) -> bytes | None:
        resp = self.http.get(self._object_url(key, "object/authenticated"),
                             headers=self.headers, timeout=self.timeout)
        if resp.status_code in (400, 404):
            return None
        return self._check(resp, "download").content

    def delete_many(self, keys: list[str]) -> int:
        valid = [k for k in keys if KEY_RE.match(k or "")]
        if not valid:
            return 0
        removed = 0
        for start in range(0, len(valid), 100):
            chunk = valid[start:start + 100]
            resp = self.http.delete(f"{self.base}/object/{quote(self.bucket)}",
                                    json={"prefixes": chunk}, headers=self.headers,
                                    timeout=self.timeout)
            self._check(resp, "delete")
            removed += len(chunk)
        return removed

    def signed_url(self, key: str) -> str | None:
        resp = self.http.post(self._object_url(key, "object/sign"),
                              json={"expiresIn": self.ttl}, headers=self.headers,
                              timeout=self.timeout)
        self._check(resp, "sign")
        body = resp.json()
        path = body.get("signedURL") or body.get("signedUrl")
        if not path:
            raise StorageError("supabase sign response had no URL")
        return path if path.startswith("http") else f"{self.base}{path}"


def build_storage(config: dict) -> LocalStorage | SupabaseStorage:
    backend = config.get("STORAGE_BACKEND", "local")
    if backend == "supabase":
        return SupabaseStorage(config["SUPABASE_URL"], config["SUPABASE_SECRET_KEY"],
                               config["SUPABASE_BUCKET"], config["SIGNED_URL_TTL"])
    if backend == "local":
        return LocalStorage(config["UPLOAD_DIR"])
    raise StorageError(f"unknown STORAGE_BACKEND: {backend}")
