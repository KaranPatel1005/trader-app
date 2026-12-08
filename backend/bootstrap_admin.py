"""Create the first super_admin invite.

    uv run python -m backend.bootstrap_admin --email E --name N [--redirect-to URL] [--again]

Prints only the invite link and its expiry. Refuses while a super_admin profile exists, unless
--again is passed. With --again, an open super_admin invite for the same email gets a fresh link
(and a new expiry) instead of a second invite, so a lapsed first link never locks the owner out.
"""
import argparse
import asyncio
import datetime as dt
import sys

from pydantic import ValidationError

from backend.api.admin_users import InviteIn, create_invite, reissue_link, welcome_url
from backend.auth.supabase_admin import AdminError, SupabaseAdmin
from backend.db import store
from backend.db.database import Database, PoolDatabase
from backend.settings import Settings
from backend.settings_store import load_settings


async def run(db: Database, admin, *, email: str, name: str, redirect_to: str, again: bool,
              now: dt.datetime) -> int:
    try:
        body = InviteIn(email=email, name=name)
    except ValidationError:
        print("Give a valid --email and a --name", file=sys.stderr)
        return 2
    async with db.transaction() as conn:
        exists = await store.super_admin_exists(conn)
        days = (await load_settings(conn)).invite_days
        pending = await store.open_invite_for(conn, body.email, "super_admin")
    try:
        if again and pending is not None:
            row, link = await reissue_link(db, admin, pending, actor=None,
                                           redirect_to=redirect_to,
                                           expires_at=now + dt.timedelta(days=days))
        elif exists and not again:
            print("A super_admin already exists; pass --again to invite another, or to get a"
                  " fresh link for a pending super_admin invite", file=sys.stderr)
            return 1
        else:
            row, link = await create_invite(db, admin, email=body.email, name=body.name,
                                            role="super_admin", actor=None, now=now, days=days,
                                            redirect_to=redirect_to)
    except AdminError as e:
        print(e.message, file=sys.stderr)
        return 1
    print(link.action_link)
    print(f"Expires: {row['expires_at'].isoformat()}")
    return 0


async def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Invite the first super_admin.")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--redirect-to", default=None)
    parser.add_argument("--again", action="store_true")
    args = parser.parse_args(argv)

    settings = Settings()
    settings.require("database_url", "supabase_url", "supabase_secret_key")
    db = PoolDatabase(settings.database_url.get_secret_value())
    admin = SupabaseAdmin(settings.supabase_url, settings.supabase_secret_key)
    await db.open()
    try:
        return await run(db, admin, email=args.email, name=args.name,
                         redirect_to=args.redirect_to or welcome_url(settings.web_origin),
                         again=args.again, now=dt.datetime.now(dt.UTC))
    finally:
        await admin.aclose()
        await db.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
