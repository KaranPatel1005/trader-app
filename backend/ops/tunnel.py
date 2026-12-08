"""The Cloudflare quick-tunnel address, read from cloudflared's metrics server (Decision 11).

Only an `https://<name>.trycloudflare.com` address is ever returned; anything else, and any error, is None.
Nothing is logged here: the caller polls every 30 s and an absent tunnel is normal.
"""
import re

import httpx2

TIMEOUT_S = 3.0
_HOSTNAME = re.compile(r"[a-z0-9-]+\.trycloudflare\.com")


async def read_quicktunnel(client: httpx2.AsyncClient, metrics_url: str) -> str | None:
    try:
        response = await client.get(metrics_url.rstrip("/") + "/quicktunnel", timeout=TIMEOUT_S)
        if response.status_code != 200:
            return None
        body = response.json()
    except Exception:
        return None
    hostname = body.get("hostname") if isinstance(body, dict) else None
    if isinstance(hostname, str) and _HOSTNAME.fullmatch(hostname):
        return "https://" + hostname
    return None
