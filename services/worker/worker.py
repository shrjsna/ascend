"""Ascend Connect Worker (System Design V2 §6):
  1. Postgres LISTEN/NOTIFY + FOR UPDATE SKIP LOCKED outbox relay -> Redis Streams (`notifications`).
  2. Redis Streams consumer group (`XREADGROUP` + `XAUTOCLAIM` crash recovery) with exponential
     backoff retry sorted set (`notifications:retry`, up to 5 attempts) and dead-letter queue
     (`notifications:dlq`), plus optional Resend email delivery.
  3. Fallback HTTP outbox loop when running without Postgres/Redis (local working-model mode).
  4. Polite event feed fetcher (robots.txt + pacing) ingesting JSON-LD / iCal feeds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import socket
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

try:
    import asyncpg
except ImportError:
    asyncpg = None  # type: ignore

try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None  # type: ignore

logging.basicConfig(level=logging.INFO, format="%(asctime)s [worker] %(levelname)s %(message)s")
log = logging.getLogger("ascend-worker")

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL")
REDIS_URL = os.getenv("REDIS_URL")
RESEND_API_KEY = os.getenv("RESEND_API_KEY")
USER_AGENT = "AscendConnectBot/0.2 (+https://ascend.local/bot)"
FEED_URLS = [u.strip() for u in os.getenv("EVENT_FEEDS", "").split(",") if u.strip()]

STREAM = "notifications"
DLQ_STREAM = "notifications:dlq"
RETRY_ZSET = "notifications:retry"
GROUP = "workers"
CONSUMER = f"{socket.gethostname()}-{os.getpid()}"
MAX_ATTEMPTS = 5


# ------------------------------------------------------------------ 1. Outbox relay (PG -> Redis Streams)

async def pg_outbox_relay(dsn: str, r: "aioredis.Redis"):
    """Dedicated direct Postgres session (port 5432) using LISTEN/NOTIFY + SKIP LOCKED fallback."""
    wake = asyncio.Event()
    con = await asyncpg.connect(dsn)
    await con.add_listener("outbox", lambda *_args: wake.set())
    log.info("Outbox relay listening on Postgres channel 'outbox'")
    try:
        while True:
            rows = await con.fetch(
                """
                with picked as (
                  select id from public.outbox
                   where dispatched_at is null
                   order by id limit 100
                   for update skip locked
                )
                update public.outbox o
                   set dispatched_at = now()
                  from picked
                 where o.id = picked.id
                returning o.id, o.topic, o.payload::text
                """
            )
            for row in rows:
                await r.xadd(
                    STREAM,
                    {"outbox_id": str(row["id"]), "topic": row["topic"], "payload": row["payload"], "attempt": "0"},
                    maxlen=100_000,
                    approximate=True,
                )
            if rows:
                log.info("Relayed %d outbox rows to Redis Stream '%s'", len(rows), STREAM)
                continue
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
    finally:
        await con.close()


# ------------------------------------------------------------------ 2. Redis Streams consumer + retries + DLQ

async def deliver_notification(client: httpx.AsyncClient, con, fields: dict[str, str]):
    topic = fields["topic"]
    payload = json.loads(fields["payload"])
    outbox_id = fields["outbox_id"]
    target = payload.get("to") or payload.get("user_id")

    if con is not None and target:
        await con.execute(
            """
            insert into public.notifications (user_id, type, source_id, payload)
            values ($1::uuid, $2, $3, $4::jsonb)
            on conflict (user_id, type, source_id) do nothing
            """,
            target, topic, outbox_id, json.dumps(payload),
        )
    if RESEND_API_KEY and payload.get("email"):
        resp = await client.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {RESEND_API_KEY}", "Idempotency-Key": f"outbox-{outbox_id}"},
            json={
                "from": os.getenv("RESEND_FROM", "Ascend <notifications@ascend.local>"),
                "to": [payload["email"]],
                "subject": f"Ascend Connect: {topic}",
                "text": json.dumps(payload),
            },
            timeout=8.0,
        )
        resp.raise_for_status()


async def streams_consumer(client: httpx.AsyncClient, r: "aioredis.Redis", dsn: str | None):
    try:
        await r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception:
        pass
    con = await asyncpg.connect(dsn) if (dsn and asyncpg is not None) else None
    log.info("Streams consumer '%s' joined group '%s'", CONSUMER, GROUP)
    try:
        while True:
            # Crash recovery: reclaim idle messages (> 60s) from dead consumers
            try:
                _next, reclaimed, _ = await r.xautoclaim(STREAM, GROUP, CONSUMER, min_idle_time=60_000, count=20)
            except Exception:
                reclaimed = []

            resp = await r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=50, block=3000)
            batch = list(reclaimed)
            for _stream, entries in resp or []:
                batch.extend(entries)

            for msg_id, raw_fields in batch:
                fields = {k.decode() if isinstance(k, bytes) else k: v.decode() if isinstance(v, bytes) else v
                          for k, v in raw_fields.items()}
                attempt = int(fields.get("attempt", "0")) + 1
                try:
                    await deliver_notification(client, con, fields)
                    await r.xack(STREAM, GROUP, msg_id)
                except Exception as exc:
                    await r.xack(STREAM, GROUP, msg_id)
                    if attempt >= MAX_ATTEMPTS:
                        await r.xadd(DLQ_STREAM, {**fields, "attempt": str(attempt), "error": str(exc)})
                        log.error("Moved outbox=%s to DLQ after %d attempts: %s", fields.get("outbox_id"), attempt, exc)
                    else:
                        delay = (2 ** attempt) + random.uniform(0, 1.0)
                        item = json.dumps({**fields, "attempt": str(attempt)})
                        await r.zadd(RETRY_ZSET, {item: time.time() + delay})
                        log.warning("Scheduled retry #%d for outbox=%s in %.1fs", attempt, fields.get("outbox_id"), delay)
    finally:
        if con is not None:
            await con.close()


async def retry_scheduler(r: "aioredis.Redis"):
    while True:
        now = time.time()
        due = await r.zrangebyscore(RETRY_ZSET, "-inf", now, start=0, num=50)
        for raw in due:
            if await r.zrem(RETRY_ZSET, raw):
                fields = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
                await r.xadd(STREAM, fields, maxlen=100_000, approximate=True)
        await asyncio.sleep(1.0)


# ------------------------------------------------------------------ 3. Local HTTP fallback + event feed fetcher

async def http_outbox_loop(client: httpx.AsyncClient):
    backoff = 1.0
    while True:
        try:
            r = await client.post(f"{API_URL}/api/outbox/process", timeout=5.0)
            r.raise_for_status()
            data = r.json()
            if data.get("delivered") or data.get("dlq"):
                log.info("Outbox processed: %s", data)
            backoff = 1.0
        except Exception as exc:
            log.warning("Outbox tick failed (%s); retrying in %.1fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2)
        await asyncio.sleep(3.0)


async def is_allowed_by_robots(client: httpx.AsyncClient, url: str) -> bool:
    parsed = urlparse(url)
    rp = RobotFileParser()
    try:
        r = await client.get(f"{parsed.scheme}://{parsed.netloc}/robots.txt", timeout=5.0)
        if r.status_code == 200:
            rp.parse(r.text.splitlines())
            return rp.can_fetch(USER_AGENT, url)
    except httpx.HTTPError:
        pass
    return True


async def feed_loop(client: httpx.AsyncClient):
    while True:
        for url in FEED_URLS:
            if not await is_allowed_by_robots(client, url):
                continue
            try:
                r = await client.get(url, headers={"User-Agent": USER_AGENT}, timeout=10.0)
                r.raise_for_status()
                fmt = "ical" if (url.endswith(".ics") or "BEGIN:VCALENDAR" in r.text) else "jsonld"
                res = await client.post(
                    f"{API_URL}/api/events/ingest",
                    json={"format": fmt, "source": urlparse(url).netloc, "content": r.text},
                    timeout=10.0,
                )
                log.info("Ingested %s -> %s", url, res.json())
            except Exception as exc:
                log.warning("Feed fetch failed for %s: %s", url, exc)
            await asyncio.sleep(1.5)
        await asyncio.sleep(1800)


async def main():
    async with httpx.AsyncClient() as client:
        tasks = [feed_loop(client)]
        if DATABASE_URL and REDIS_URL and asyncpg is not None and aioredis is not None:
            log.info("Starting production worker (Postgres LISTEN/NOTIFY + Redis Streams)")
            r = aioredis.from_url(REDIS_URL)
            tasks.extend([
                pg_outbox_relay(DATABASE_URL, r),
                streams_consumer(client, r, DATABASE_URL),
                retry_scheduler(r),
            ])
        else:
            log.info("Starting local-mode worker against %s", API_URL)
            tasks.append(http_outbox_loop(client))
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
