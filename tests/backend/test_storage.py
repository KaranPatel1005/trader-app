"""StorageClient against httpx2.MockTransport: no network, no real Supabase."""
import json
import logging

import httpx2
import pytest
from pydantic import SecretStr

from backend.storage import BUCKET, StorageClient, StorageError

BASE = "https://p.supabase.co"
KEY = "sb_secret_x"


def make(handler) -> StorageClient:
    return StorageClient(BASE, SecretStr(KEY),
                         httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


async def test_ensure_bucket_private_and_tolerates_exists(caplog):
    seen = []

    def ok(req):
        seen.append(req)
        return httpx2.Response(200, json={"name": BUCKET})

    await make(ok).ensure_bucket()
    req = seen[0]
    assert req.method == "POST" and str(req.url) == f"{BASE}/storage/v1/bucket"
    assert json.loads(req.content) == {"id": "stock-days", "name": "stock-days", "public": False}
    assert req.headers["apikey"] == KEY and "authorization" not in req.headers
    assert req.extensions["timeout"]["read"] == 10.0

    for status in (400, 409):
        await make(lambda req, s=status: httpx2.Response(
            s, json={"statusCode": "409", "error": "Duplicate",
                     "message": "The resource already exists"})).ensure_bucket()

    with pytest.raises(StorageError) as info:
        await make(lambda req: httpx2.Response(400, json={"message": "bad SECRETBODY"})) \
            .ensure_bucket()
    assert "SECRETBODY" not in str(info.value)

    caplog.set_level(logging.DEBUG)
    with pytest.raises(StorageError) as info:
        await make(lambda req: httpx2.Response(500, text="boom SECRETBODY")).ensure_bucket()
    assert info.value.status == 502 and str(info.value) == "Supabase storage call failed"
    assert "SECRETBODY" not in str(info.value) and "SECRETBODY" not in caplog.text
    assert KEY not in caplog.text


async def test_upload_path_headers_and_no_key_leak(caplog):
    seen = []

    def ok(req):
        seen.append(req)
        return httpx2.Response(200, json={"Key": "x"})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(ok),
                                headers={"Authorization": f"Bearer {KEY}"})
    await StorageClient(BASE + "/", SecretStr(KEY), client).upload(
        "2026/12/08/M&M.json.gz", b"\x1f\x8bdata")
    req = seen[0]
    assert req.method == "POST"
    assert req.url.raw_path.decode() == "/storage/v1/object/stock-days/2026/12/08/M%26M.json.gz"
    assert req.headers["apikey"] == KEY and "authorization" not in req.headers
    assert req.headers["content-type"] == "application/gzip"
    assert req.headers["x-upsert"] == "true"
    assert req.content == b"\x1f\x8bdata"

    caplog.set_level(logging.DEBUG)
    with pytest.raises(StorageError) as info:
        await make(lambda req: httpx2.Response(403, text=f"denied {KEY}")).upload(
            "2026/12/08/TCS.json.gz", b"x")
    assert KEY not in str(info.value) and KEY not in repr(info.value)
    assert KEY not in caplog.text and "denied" not in caplog.text

    def broken(req):
        raise httpx2.ConnectError(f"cannot reach {KEY}")

    with pytest.raises(StorageError) as info:
        await make(broken).upload("2026/12/08/TCS.json.gz", b"x")
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert KEY not in caplog.text and "ConnectError" in caplog.text
    assert KEY not in repr(make(ok))


@pytest.mark.parametrize("path", ["", "a//b", "../x", "a/./b", "/a", "a/"])
async def test_upload_refuses_unsafe_paths(path):
    calls = []
    with pytest.raises(ValueError):
        await make(lambda req: calls.append(req) or httpx2.Response(200)).upload(path, b"x")
    assert calls == []


async def test_download_reads_object_with_secret_key_in_apikey_header():
    seen = []

    def ok(req):
        seen.append(req)
        return httpx2.Response(200, content=b"GZ")

    assert await make(ok).download("2026/12/08/TCS.json.gz") == b"GZ"
    req = seen[0]
    assert req.method == "GET"
    assert str(req.url) == f"{BASE}/storage/v1/object/stock-days/2026/12/08/TCS.json.gz"
    assert req.headers["apikey"] == KEY and "authorization" not in req.headers
    assert req.extensions["timeout"]["read"] == 10.0


async def test_download_failure_is_storage_error_without_leaking(caplog):
    with pytest.raises(StorageError) as info:
        await make(lambda req: httpx2.Response(404, json={"message": "SECRETBODY"})).download("a/b")
    assert info.value.status == 502 and "SECRETBODY" not in caplog.text
    assert KEY not in caplog.text
    with pytest.raises(ValueError):
        await make(lambda req: httpx2.Response(200)).download("../x")
