"""read_quicktunnel against httpx2.MockTransport: no cloudflared, no network."""
import httpx2

from backend.ops.tunnel import read_quicktunnel

METRICS = "http://127.0.0.1:20241"


def client(handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


async def test_read_quicktunnel_accepts_only_trycloudflare():
    seen = []

    def make(status, body):
        def handler(request):
            seen.append((str(request.url), request.extensions.get("timeout")))
            return httpx2.Response(status, json=body)
        return handler

    async with client(make(200, {"hostname": "abc-def.trycloudflare.com"})) as c:
        assert await read_quicktunnel(c, METRICS) == "https://abc-def.trycloudflare.com"
    assert seen[0][0] == METRICS + "/quicktunnel"
    assert seen[0][1]["connect"] == 3.0 and seen[0][1]["read"] == 3.0
    for status, body in ((200, {"hostname": "evil.com"}),
                         (200, {"hostname": "x.trycloudflare.com.evil.com"}),
                         (200, {"hostname": "a.b.trycloudflare.com"}),
                         (200, {"hostname": "ABC.trycloudflare.com"}),
                         (200, {"hostname": "abc.trycloudflare.com\n"}),
                         (200, {"hostname": ""}),
                         (200, {"hostname": 7}),
                         (200, ["abc.trycloudflare.com"]),
                         (500, {"hostname": "abc.trycloudflare.com"})):
        async with client(make(status, body)) as c:
            assert await read_quicktunnel(c, METRICS) is None, (status, body)


async def test_read_quicktunnel_error_or_bad_json_is_none():
    def boom(request):
        raise httpx2.ConnectError("refused")

    async with client(boom) as c:
        assert await read_quicktunnel(c, METRICS) is None

    async with client(lambda r: httpx2.Response(200, content=b"not json")) as c:
        assert await read_quicktunnel(c, METRICS) is None
