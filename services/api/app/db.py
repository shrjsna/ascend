"""Production Postgres (asyncpg + RLS) and Redis pub/sub layer per System Design V2 §3.2.

When DATABASE_URL / REDIS_URL are configured (Docker / Fly.io / Supabase), request handlers
execute inside `as_user(claims)` so Postgres Row-Level Security applies identically to PostgREST,
and chat messages fan out to the Rust WebSocket gateway via `PUBLISH conv:{id}`.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from typing import Any

try:
    import asyncpg
except ImportError:  # local working-model mode without asyncpg wheel
    asyncpg = None  # type: ignore

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None  # type: ignore

pool: Any = None
redis_client: Any = None


async def init_connections():
    global pool, redis_client
    dsn = os.getenv("DATABASE_URL")
    if dsn and asyncpg is not None:
        pool = await asyncpg.create_pool(
            dsn,
            min_size=5,
            max_size=20,
            statement_cache_size=0,  # required behind Supavisor / PgBouncer transaction pooling
            command_timeout=5,
        )
    r_url = os.getenv("REDIS_URL")
    if r_url and aioredis is not None:
        redis_client = aioredis.from_url(r_url, decode_responses=False)


async def close_connections():
    global pool, redis_client
    if pool is not None:
        await pool.close()
        pool = None
    if redis_client is not None:
        await redis_client.aclose()
        redis_client = None


@asynccontextmanager
async def as_user(claims: dict[str, Any]):
    """Run Postgres queries with RLS enforced as the authenticated user."""
    if pool is None:
        raise RuntimeError("DATABASE_URL not configured")
    async with pool.acquire() as con:
        async with con.transaction():
            await con.execute(
                "select set_config('request.jwt.claims', $1, true)",
                json.dumps(claims),
            )
            await con.execute("set local role authenticated")
            yield con


async def publish_conv_event(conversation_id: str, envelope: dict[str, Any]):
    """Fan out a persisted message to all Rust gateway instances via Redis pub/sub."""
    if redis_client is None:
        return
    try:
        await redis_client.publish(f"conv:{conversation_id}", json.dumps(envelope).encode())
    except Exception:
        # Delivery is still durable in Postgres; clients backfill via GET /api/messages?after=
        pass


async def publish_sys_revoke(user_id: str):
    """Tell all Rust gateway instances to immediately drop subscriptions for a blocked user."""
    if redis_client is None:
        return
    try:
        await redis_client.publish("sys:revoke", json.dumps({"user_id": user_id}).encode())
    except Exception:
        pass
