"""Postgres RLS-enforced repository adapter (System Design V2 §3.2).

Every function executes inside `as_user(claims)` so Postgres Row-Level Security
and transactional RPCs from migrations 004–007 are the single source of truth.
"""

from __future__ import annotations

import json
from typing import Any

from .db import as_user, publish_conv_event, publish_sys_revoke


async def pg_nearby_events(
    claims: dict[str, Any], lat: float, lng: float, radius_km: int, kinds: list[str]
) -> list[dict[str, Any]]:
    async with as_user(claims) as con:
        rows = await con.fetch(
            "select * from public.nearby_events($1, $2, $3, $4)",
            lat, lng, radius_km, kinds,
        )
        return [dict(r) for r in rows]


async def pg_rsvp(claims: dict[str, Any], event_id: str, user_id: str, visibility: str, looking_for_team: bool):
    async with as_user(claims) as con:
        await con.execute(
            """
            insert into public.event_attendees (event_id, user_id, visibility, looking_for_team)
            values ($1::uuid, $2::uuid, $3, $4)
            on conflict (event_id, user_id) do update
              set visibility = excluded.visibility, looking_for_team = excluded.looking_for_team
            """,
            event_id, user_id, visibility, looking_for_team,
        )


async def pg_get_attendees(claims: dict[str, Any], event_id: str) -> list[dict[str, Any]]:
    async with as_user(claims) as con:
        rows = await con.fetch("select * from public.get_event_attendees($1::uuid)", event_id)
        return [dict(r) for r in rows]


async def pg_accept_join_request(claims: dict[str, Any], request_id: str):
    async with as_user(claims) as con:
        await con.execute("select public.accept_join_request($1::uuid)", request_id)


async def pg_request_dm(claims: dict[str, Any], target_id: str, intro: str) -> str:
    async with as_user(claims) as con:
        cid = await con.fetchval("select public.request_dm($1::uuid, $2)", target_id, intro)
        return str(cid)


async def pg_respond_dm(claims: dict[str, Any], conv_id: str, accept: bool):
    async with as_user(claims) as con:
        await con.execute("select public.respond_dm_request($1::uuid, $2)", conv_id, accept)


async def pg_can_join_conversation(claims: dict[str, Any], conv_id: str, user_id: str) -> bool:
    async with as_user(claims) as con:
        row = await con.fetchrow(
            "select conversation_id from public.conversation_members where conversation_id = $1::uuid and user_id = $2::uuid",
            conv_id, user_id,
        )
        return row is not None


async def pg_send_message(
    claims: dict[str, Any], conv_id: str, sender_id: str, body: str, client_id: str
) -> dict[str, Any]:
    async with as_user(claims) as con:
        row = await con.fetchrow(
            """
            insert into public.messages (conversation_id, sender_id, body, client_id)
            values ($1::uuid, $2::uuid, $3, $4::uuid)
            on conflict (sender_id, client_id) do update set body = public.messages.body
            returning id, conversation_id::text, sender_id::text, body, client_id::text, created_at
            """,
            conv_id, sender_id, body, client_id,
        )
    msg = dict(row)
    msg["created_at"] = msg["created_at"].isoformat()
    await publish_conv_event(conv_id, {"v": 1, "type": "message", "conversation_id": conv_id, "message": msg})
    return msg


async def pg_block_user(claims: dict[str, Any], target_id: str):
    async with as_user(claims) as con:
        await con.execute("select public.block_user($1::uuid)", target_id)
    await publish_sys_revoke(target_id)


async def pg_set_location(claims: dict[str, Any], lat: float, lng: float):
    async with as_user(claims) as con:
        await con.execute("select public.set_my_location($1, $2)", lat, lng)


async def pg_export_data(claims: dict[str, Any]) -> dict[str, Any]:
    async with as_user(claims) as con:
        raw = await con.fetchval("select public.export_my_data()")
        return json.loads(raw) if isinstance(raw, str) else dict(raw or {})


async def pg_search_users(claims: dict[str, Any], query: str, limit: int = 20) -> list[dict[str, Any]]:
    async with as_user(claims) as con:
        rows = await con.fetch("select * from public.search_users($1, $2)", query, limit)
        return [
            {
                "user_id": str(r["user_id"]),
                "handle": r["handle"],
                "username": r["username"],
                "college": r["college"] or "",
                "skills": list(r["skills"] or []),
                "is_demo": False,
                "dm_id": str(r["dm_id"]) if r["dm_id"] else None,
                "dm_status": r["dm_status"],
            }
            for r in rows
        ]


async def pg_list_conversations(claims: dict[str, Any], user_id: str) -> list[dict[str, Any]]:
    async with as_user(claims) as con:
        rows = await con.fetch(
            """
            select c.id::text, c.kind, c.status, coalesce(c.created_by::text, '') as created_by,
                   c.event_id::text, c.team_id::text,
                   (select m.body from public.messages m where m.conversation_id = c.id order by m.id desc limit 1) as last_message
              from public.conversations c
              join public.conversation_members cm on cm.conversation_id = c.id
             where cm.user_id = $1::uuid
             order by c.created_at desc
            """,
            user_id,
        )
        return [
            {
                "id": r["id"], "kind": r["kind"], "status": r["status"],
                "title": r["kind"].upper() + " · " + r["id"][:8],
                "created_by": r["created_by"],
                "is_incoming_request": r["kind"] == "dm" and r["status"] == "pending" and r["created_by"] != user_id,
                "members": [], "event_id": r["event_id"], "team_id": r["team_id"],
                "last_message": r["last_message"] or "",
            }
            for r in rows
        ]


async def pg_get_messages(claims: dict[str, Any], conv_id: str, after: int = 0) -> list[dict[str, Any]]:
    async with as_user(claims) as con:
        rows = await con.fetch(
            """
            select m.id, m.conversation_id::text, m.sender_id::text, m.body, m.client_id::text, m.created_at
              from public.messages m
             where m.conversation_id = $1::uuid and m.id > $2
             order by m.id asc
             limit 100
            """,
            conv_id, after,
        )
        return [{**dict(r), "created_at": r["created_at"].isoformat()} for r in rows]
