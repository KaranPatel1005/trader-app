"""Helpers for tests/db: users and running SQL as a Supabase API role."""
import json
import uuid
from contextlib import asynccontextmanager

from psycopg import sql


async def make_user(conn, email: str, role: str = "learner", name: str = "Test") -> str:
    """An auth.users row plus its profiles row; returns the user id as a str."""
    uid = str(uuid.uuid4())
    await conn.execute(
        "insert into auth.users (instance_id, id, aud, role, email, created_at, updated_at)"
        " values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated',"
        " %s, now(), now())", [uid, email])
    await conn.execute("insert into profiles (id, name, email, role) values (%s, %s, %s, %s)",
                       [uid, name, email, role])
    return uid


@asynccontextmanager
async def as_role(conn, role: str, uid: str | None = None):
    """Run the block as `role` with JWT claims for `uid`, inside its own savepoint. Rolling the
    savepoint back undoes SET LOCAL even when the transaction aborted, so no reset is needed."""
    claims = {"role": role} if uid is None else {"role": role, "sub": uid}
    async with conn.transaction(force_rollback=True):
        await conn.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        await conn.execute("select set_config('request.jwt.claims', %s, true)",
                           [json.dumps(claims)])
        yield
