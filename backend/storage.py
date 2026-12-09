"""The Supabase Storage client for the private `stock-days` bucket.

It follows SupabaseAdmin's conventions: the secret key goes only in the `apikey` header (never an
Authorization header) and is held as a SecretStr, calls time out after 10 s, and a failure
becomes StorageError with a fixed message. Nothing here logs or raises the key or a response
body; a log line carries the HTTP status or the exception type name only.
"""
import logging
from urllib.parse import quote

import httpx2
from pydantic import SecretStr

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
BUCKET = "stock-days"
FAILED = "Supabase storage call failed"


class StorageError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _already_exists(response: httpx2.Response) -> bool:
    if response.status_code not in (400, 409):
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    return any(isinstance(body.get(k), str) and "already exists" in body[k].lower()
               for k in ("message", "error"))


def _object_path(path: str) -> str:
    """`path` with each segment percent-quoted; refuses empty, '.' and '..' segments."""
    segments = path.split("/")
    if any(s in ("", ".", "..") for s in segments):
        raise ValueError("unsafe storage object path")
    return "/".join(quote(s, safe="") for s in segments)


class StorageClient:
    def __init__(self, base_url: str, secret_key: SecretStr,
                 client: httpx2.AsyncClient | None = None):
        self._base = base_url.rstrip("/")
        self._key = secret_key
        self._client = client if client is not None else httpx2.AsyncClient()
        self._owns_client = client is None

    def __repr__(self) -> str:
        return f"StorageClient({self._base!r})"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _send(self, what: str, request: httpx2.Request) -> httpx2.Response:
        request.headers.pop("authorization", None)
        request.headers["apikey"] = self._key.get_secret_value()
        try:
            return await self._client.send(request)
        except httpx2.HTTPError as e:
            log.warning("supabase storage %s failed: %s", what, type(e).__name__)
            raise StorageError(502, FAILED) from None

    def _fail(self, what: str, response: httpx2.Response) -> StorageError:
        log.warning("supabase storage %s failed: HTTP %s", what, response.status_code)
        return StorageError(502, FAILED)

    async def ensure_bucket(self) -> None:
        """Create the private bucket; one that already exists counts as done."""
        request = self._client.build_request(
            "POST", self._base + "/storage/v1/bucket",
            json={"id": BUCKET, "name": BUCKET, "public": False}, timeout=TIMEOUT_S)
        response = await self._send("ensure_bucket", request)
        if response.is_success or _already_exists(response):
            return
        raise self._fail("ensure_bucket", response)

    async def upload(self, path: str, data: bytes) -> None:
        """Write (or overwrite) the gzip object at `path` inside the bucket."""
        url = f"{self._base}/storage/v1/object/{BUCKET}/{_object_path(path)}"
        request = self._client.build_request(
            "POST", url, content=data, timeout=TIMEOUT_S,
            headers={"content-type": "application/gzip", "x-upsert": "true"})
        response = await self._send("upload", request)
        if not response.is_success:
            raise self._fail("upload", response)

    async def download(self, path: str) -> bytes:
        """The bytes of the object at `path` inside the bucket; any non-200 is a StorageError."""
        url = f"{self._base}/storage/v1/object/{BUCKET}/{_object_path(path)}"
        request = self._client.build_request("GET", url, timeout=TIMEOUT_S)
        response = await self._send("download", request)
        if response.status_code != 200:
            raise self._fail("download", response)
        return response.content
