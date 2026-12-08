"""The Supabase Auth admin client: invite links, deleting and banning users.

The secret key goes only in the `apikey` header (never an Authorization header) and is held as
a SecretStr. Nothing here logs or raises the key, a response body or an action link: a failed
call becomes AdminError with a plain message.
"""
import logging
import uuid
from dataclasses import dataclass, field

import httpx2
from pydantic import SecretStr

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
BAN_FOREVER = "876000h"
FAILED = "Supabase admin call failed"


class AdminError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class InviteLink:
    user_id: str
    action_link: str = field(repr=False)  # carries a sign-in token


def _user_path(user_id) -> str:
    return f"/auth/v1/admin/users/{uuid.UUID(str(user_id))}"


def _error_code(response: httpx2.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("error_code") if isinstance(body, dict) else None


class SupabaseAdmin:
    def __init__(self, base_url: str, secret_key: SecretStr,
                 client: httpx2.AsyncClient | None = None):
        self._base = base_url.rstrip("/")
        self._key = secret_key
        self._client = client if client is not None else httpx2.AsyncClient()
        self._owns_client = client is None

    def __repr__(self) -> str:
        return f"SupabaseAdmin({self._base!r})"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _call(self, what: str, method: str, path: str, body: dict | None,
                    ok_404: bool = False) -> httpx2.Response:
        request = self._client.build_request(method, self._base + path, json=body,
                                             timeout=TIMEOUT_S)
        request.headers.pop("authorization", None)
        request.headers["apikey"] = self._key.get_secret_value()
        try:
            response = await self._client.send(request)
        except httpx2.HTTPError as e:
            log.warning("supabase admin %s failed: %s", what, type(e).__name__)
            raise AdminError(502, FAILED) from None
        if response.is_success or (ok_404 and response.status_code == 404):
            return response
        if response.status_code == 422 and _error_code(response) == "email_exists":
            raise AdminError(409, "This email already has an account")
        log.warning("supabase admin %s failed: HTTP %s", what, response.status_code)
        raise AdminError(502, FAILED)

    async def generate_invite(self, email: str, name: str, redirect_to: str | None) -> InviteLink:
        response = await self._call(
            "generate_link", "POST", "/auth/v1/admin/generate_link",
            {"type": "invite", "email": email, "data": {"name": name},
             "redirect_to": redirect_to})
        try:
            body = response.json()
            user_id, link = body["id"], body["action_link"]
        except (ValueError, KeyError, TypeError):
            log.warning("supabase admin generate_link: unexpected response shape")
            raise AdminError(502, FAILED) from None
        try:
            user_id = str(uuid.UUID(user_id))
        except (ValueError, TypeError, AttributeError):
            user_id = None
        if user_id is None or not (isinstance(link, str) and link):
            log.warning("supabase admin generate_link: unexpected response shape")
            raise AdminError(502, FAILED)
        return InviteLink(user_id, link)

    async def delete_user(self, user_id) -> None:
        """Delete the auth user; one that is already gone (404) counts as done."""
        await self._call("delete_user", "DELETE", _user_path(user_id), None, ok_404=True)

    async def set_banned(self, user_id, banned: bool) -> None:
        await self._call("set_banned", "PUT", _user_path(user_id),
                         {"ban_duration": BAN_FOREVER if banned else "none"})
