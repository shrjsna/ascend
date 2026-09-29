"""Ascend Connect FastAPI service: events, geo search, matching, teams, realtime chat, safety & feedback."""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

try:
    import orjson as _orjson  # noqa: F401
    from fastapi.responses import ORJSONResponse as DefaultResponseClass
except ImportError:
    DefaultResponseClass = JSONResponse  # type: ignore

try:
    import ascend_core as _rust_core
except ImportError:
    _rust_core = None

from . import db, pg_repo

from ascend_match import (
    Person,
    RawEvent,
    Role,
    TeamSpec,
    UserProfile,
    WorkMarker,
    apply_work_marker,
    auto_form,
    learn_event_weights,
    learn_team_weights,
    match_jd,
    parse_ical_events,
    parse_jd,
    parse_jsonld_events,
)

from .schemas import (
    ConsentUpdate,
    DmRequestCreate,
    DmRespondRequest,
    EventCreate,
    EventIngestPayload,
    FeedbackOutcomeIn,
    JdMatchRequest,
    JoinRequestCreate,
    LocationUpdate,
    LoginRequest,
    MessageCreate,
    ProfileUpdate,
    RegisterRequest,
    ReportCreate,
    RsvpRequest,
    TeamCreate,
    WorkMarkerCreate,
)
from .store import AttendeeRecord, ConversationRecord, JoinRequestRecord, TeamRecord, store

@asynccontextmanager
async def lifespan(_app: FastAPI):
    await db.init_connections()
    try:
        yield
    finally:
        await db.close_connections()


app = FastAPI(title="Ascend Connect API", version="0.2.0", lifespan=lifespan, default_response_class=DefaultResponseClass)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


LOCAL_JWT_SECRET = os.getenv("LOCAL_JWT_SECRET", "ascend-local-dev-jwt-secret-change-in-prod")


def _issue_local_jwt(user_id: str, username: str) -> str:
    return jwt.encode({"sub": user_id, "username": username, "role": "authenticated"}, LOCAL_JWT_SECRET, algorithm="HS256")


def current_user(
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
) -> str:
    """Resolve authenticated user id from Bearer JWT (Supabase or local multi-user JWT) or X-User-Id."""
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        for secret in [os.getenv("SUPABASE_JWT_SECRET"), LOCAL_JWT_SECRET]:
            if not secret:
                continue
            try:
                payload = jwt.decode(token, secret, algorithms=["HS256"], options={"verify_aud": False})
                uid = str(payload["sub"])
                if uid not in store.profiles:
                    store.usernames[uid] = str(payload.get("username", uid))
                    store.profiles[uid] = UserProfile(Person(uid, {"python": 0.6}))
                return uid
            except jwt.PyJWTError:
                continue
        raise HTTPException(401, detail="INVALID_TOKEN")
    uid = x_user_id or "u-demo"
    if uid not in store.profiles:
        store.usernames[uid] = uid
        store.profiles[uid] = UserProfile(Person(uid, {"python": 0.6}))
    return uid


# ------------------------------------------------------------------ Multi-User Auth & Profile

@app.post("/api/auth/register", status_code=201)
def register(body: RegisterRequest):
    try:
        user = store.register_user(
            body.email, body.password, body.username, body.college,
            body.skills, body.target_skills, body.goals, body.level,
            handle=body.handle,
        )
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return {"token": _issue_local_jwt(user["id"], user["username"]), "user": user}


@app.post("/api/auth/login")
def login(body: LoginRequest):
    try:
        user = store.authenticate_user(body.email, body.password)
    except PermissionError as exc:
        raise HTTPException(401, detail=str(exc)) from exc
    return {"token": _issue_local_jwt(user["id"], user["username"]), "user": user}


@app.get("/api/auth/me")
def get_me(user_id: str = Depends(current_user)):
    return store.user_summary(user_id)


@app.put("/api/profile/me")
def update_my_profile(body: ProfileUpdate, user_id: str = Depends(current_user)):
    return store.update_user_profile(
        user_id, body.username, body.college, body.skills, body.target_skills, body.goals, body.level
    )


@app.get("/api/skills")
def list_skills():
    return {
        "skills": [
            {"slug": slug, "name": store.graph.names[slug], "category": str(store.graph.category[i])}
            for i, slug in enumerate(store.graph.slugs)
        ]
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "events": len(store.event_engine.events),
        "teams": len(store.teams),
        "pg_connected": db.pool is not None,
        "redis_connected": db.redis_client is not None,
        "rust_core_loaded": _rust_core is not None,
        "cache": store.event_engine.cache.stats.__dict__,
    }


@app.get("/internal/conversations/{conversation_id}/can-join")
async def internal_can_join(conversation_id: str, user_id: str = Depends(current_user)):
    """Used by the Rust WebSocket gateway to authorize room subscriptions (cached 60s)."""
    if db.pool is not None:
        allowed = await pg_repo.pg_can_join_conversation({"sub": user_id, "role": "authenticated"}, conversation_id, user_id)
        if not allowed:
            raise HTTPException(403, detail="FORBIDDEN")
        return {"allowed": True}
    conv = store.conversations.get(conversation_id)
    if not conv or user_id not in conv.members:
        raise HTTPException(403, detail="FORBIDDEN")
    return {"allowed": True}


# ------------------------------------------------------------------ Events & Geo Search

@app.get("/api/events/nearby")
def nearby_events(
    lat: float = Query(12.9716, ge=-90, le=90),
    lng: float = Query(77.5946, ge=-180, le=180),
    radius_km: float = Query(25.0, ge=1.0, le=200.0),
    kinds: list[str] | None = Query(default=None),
    include_online: bool = Query(default=False),
    k: int = Query(20, ge=1, le=100),
    user_id: str = Depends(current_user),
):
    profile = store.profiles[user_id]
    hits = store.event_engine.search(
        profile, lat, lng, radius_km,
        kinds=set(kinds) if kinds else None,
        include_online=include_online, k=k,
    )
    session_id = f"ev-{uuid.uuid4().hex[:10]}"
    for h in hits:
        store.event_feedback.log_impression(session_id, h.event.id, h.features)
    return {
        "session_id": session_id,
        "radius_km": radius_km,
        "cache_stats": store.event_engine.cache.stats.__dict__,
        "items": [
            {
                "id": h.event.id,
                "title": h.event.title,
                "description": h.event.description,
                "kind": h.event.kind,
                "starts_at": h.event.starts_at.isoformat(),
                "ends_at": h.event.ends_at.isoformat(),
                "venue_name": h.event.venue_name,
                "city": h.event.city,
                "is_online": h.event.is_online,
                "url": h.event.url,
                "skills": list(h.event.skills.keys()),
                "attendee_count": len(h.event.attendee_ids),
                "attending": store.is_attending(h.event.id, user_id),
                "distance_km": round(h.distance_km, 2) if h.distance_km is not None else None,
                "score": round(h.score, 4),
                "cache_status": h.cache_status,
                "reasons": h.reasons,
                "features": h.features,
            }
            for h in hits
        ],
    }


@app.post("/api/events", status_code=201)
def create_event(body: EventCreate, user_id: str = Depends(current_user)):
    raw = RawEvent(
        source="user", source_id=uuid.uuid4().hex[:12], title=body.title,
        description=body.description, starts_at=body.starts_at, ends_at=body.ends_at,
        lat=body.lat, lng=body.lng, venue_name=body.venue_name, city=body.city,
        is_online=body.is_online, url=body.url, kind_hint=body.kind,
    )
    evs, _ = store.ingestor.ingest([raw])
    ev = evs[0]
    store.event_engine.upsert(ev)
    store.attendees.setdefault(ev.id, {})
    store.conversations.setdefault(
        f"event-{ev.id}", ConversationRecord(f"event-{ev.id}", "event", set(), event_id=ev.id)
    )
    return {"id": ev.id, "title": ev.title, "skills": list(ev.skills.keys())}


@app.post("/api/events/ingest")
def ingest_events(body: EventIngestPayload, _user: str = Depends(current_user)):
    raws = (
        parse_jsonld_events(body.content, source=body.source)
        if body.format == "jsonld"
        else parse_ical_events(body.content, source=body.source)
    )
    evs, merged = store.ingestor.ingest(raws)
    for ev in evs:
        store.event_engine.upsert(ev)
        store.attendees.setdefault(ev.id, {})
        store.conversations.setdefault(
            f"event-{ev.id}", ConversationRecord(f"event-{ev.id}", "event", set(), event_id=ev.id)
        )
    return {"parsed": len(raws), "upserted": len(evs), "merged_duplicates": merged}


@app.post("/api/events/{event_id}/rsvp")
def rsvp_event(event_id: str, body: RsvpRequest, user_id: str = Depends(current_user)):
    ev = store.event_engine.events.get(event_id)
    if not ev:
        raise HTTPException(404, detail="EVENT_NOT_FOUND")
    store.attendees.setdefault(event_id, {})[user_id] = AttendeeRecord(
        event_id, user_id, body.visibility, body.looking_for_team
    )
    ev.attendee_ids.add(user_id)
    conv = store.conversations.get(f"event-{event_id}")
    if conv:
        conv.members.add(user_id)
    return {"event_id": event_id, "attending": True, "visibility": body.visibility}


@app.get("/api/events/{event_id}/attendees")
def list_event_attendees(event_id: str, user_id: str = Depends(current_user)):
    """Event-scoped attendee list: callers must be attending; hidden & blocked users are excluded."""
    if not store.is_attending(event_id, user_id):
        raise HTTPException(403, detail="RSVP_REQUIRED_TO_VIEW_ATTENDEES")
    out = []
    for uid, rec in store.attendees.get(event_id, {}).items():
        if uid == user_id or rec.visibility != "attendees" or store.social.is_blocked(user_id, uid):
            continue
        p = store.profiles[uid].person
        out.append({
            "user_id": uid,
            "username": store.usernames.get(uid, uid),
            "college": p.college,
            "skills": list(p.skills.keys()),
            "goals": p.goals,
            "level": p.level,
            "looking_for_team": rec.looking_for_team,
        })
    return {"event_id": event_id, "attendees": out}


# ------------------------------------------------------------------ Teams & Matching

@app.get("/api/events/{event_id}/teams")
def list_teams(event_id: str, user_id: str = Depends(current_user)):
    if not store.is_attending(event_id, user_id):
        raise HTTPException(403, detail="RSVP_REQUIRED")
    items = []
    for t in store.teams.values():
        if t.event_id != event_id or store.social.is_blocked(user_id, t.owner_id):
            continue
        items.append({
            "id": t.id, "name": t.name, "owner_id": t.owner_id,
            "capacity": t.spec.capacity, "member_count": len(t.member_ids),
            "members": [{"id": m, "username": store.usernames.get(m, m)} for m in t.member_ids],
            "roles": [{"name": r.name, "skills": r.skills, "count": r.count, "must": list(r.must)}
                      for r in t.spec.roles],
            "conversation_id": f"team-{t.id}",
        })
    return {"teams": items}


@app.post("/api/teams", status_code=201)
def create_team(body: TeamCreate, user_id: str = Depends(current_user)):
    if not store.is_attending(body.event_id, user_id):
        raise HTTPException(403, detail="RSVP_REQUIRED")
    tid = f"team-{uuid.uuid4().hex[:8]}"
    spec = TeamSpec(
        id=tid, capacity=body.capacity,
        roles=[Role(r.name, r.skills, r.count, tuple(r.must)) for r in body.roles],
        goals=body.goals, commitment_hours=body.commitment_hours,
        mode=body.mode, min_overlap_hours=body.min_overlap_hours,
    )
    store.teams[tid] = TeamRecord(tid, body.event_id, user_id, body.name, spec, [user_id])
    store.conversations[f"team-{tid}"] = ConversationRecord(
        f"team-{tid}", "team", {user_id}, event_id=body.event_id, team_id=tid
    )
    return {"id": tid, "name": body.name, "conversation_id": f"team-{tid}"}


@app.get("/api/teams/{team_id}/suggestions")
def suggest_teammates(team_id: str, k: int = Query(10, ge=1, le=50), user_id: str = Depends(current_user)):
    team = store.teams.get(team_id)
    if not team:
        raise HTTPException(404, detail="TEAM_NOT_FOUND")
    if not store.is_attending(team.event_id, user_id):
        raise HTTPException(403, detail="RSVP_REQUIRED")

    members = [store.profiles[m].person for m in team.member_ids]
    taken = {m for t in store.teams.values() if t.event_id == team.event_id for m in t.member_ids}
    pool = [
        store.profiles[uid].person
        for uid, rec in store.attendees.get(team.event_id, {}).items()
        if uid not in taken and rec.looking_for_team and rec.visibility == "attendees"
    ]
    sugs = store.team_scorer.suggest(team.spec, members, pool, k=k)
    session_id = f"tm-{uuid.uuid4().hex[:10]}"
    for s in sugs:
        bd = store.team_scorer.evaluate(team.spec, members + [store.profiles[s.person_id].person])
        store.team_feedback.log_impression(
            session_id, s.person_id,
            {"cov": bd.cov, "role": bd.role, "goal": bd.goal, "social": bd.social, "div": bd.div},
        )
    return {
        "session_id": session_id,
        "team_id": team_id,
        "suggestions": [
            {
                "user_id": s.person_id,
                "username": store.usernames.get(s.person_id, s.person_id),
                "score": round(s.score, 4),
                "delta": round(s.delta, 4),
                "team_fit": round(s.team_fit, 3),
                "candidate_fit": round(s.candidate_fit, 3),
                "role": s.role,
                "reasons": s.reasons,
            }
            for s in sugs
        ],
    }


@app.post("/api/events/{event_id}/auto-form")
def auto_form_event(event_id: str, user_id: str = Depends(current_user)):
    if not store.is_attending(event_id, user_id):
        raise HTTPException(403, detail="RSVP_REQUIRED")
    existing = [
        (t.spec, [store.profiles[m].person for m in t.member_ids])
        for t in store.teams.values() if t.event_id == event_id
    ]
    people = [
        store.profiles[uid].person
        for uid, rec in store.attendees.get(event_id, {}).items()
        if rec.looking_for_team and rec.visibility == "attendees"
    ]
    template = existing[0][0] if existing else TeamSpec(
        "auto", 4, [Role("frontend", {"react": 1.0}), Role("backend", {"python": 1.0, "sql": 0.6})]
    )
    res = auto_form(people, store.team_scorer, template, existing=existing, time_budget_ms=250)
    return {
        "objective": round(res.objective, 4),
        "greedy_objective": round(res.greedy_objective, 4),
        "swaps": res.swaps,
        "unassigned": [p.id for p in res.unassigned],
        "teams": [
            {"id": t.spec.id, "utility": round(t.utility, 4),
             "members": [{"id": p.id, "username": store.usernames.get(p.id, p.id)} for p in t.members]}
            for t in res.teams
        ],
    }


@app.post("/api/teams/{team_id}/join-requests", status_code=201)
def create_join_request(team_id: str, body: JoinRequestCreate, user_id: str = Depends(current_user)):
    team = store.teams.get(team_id)
    if not team:
        raise HTTPException(404, detail="TEAM_NOT_FOUND")
    if not store.is_attending(team.event_id, user_id) or store.social.is_blocked(user_id, team.owner_id):
        raise HTTPException(403, detail="FORBIDDEN")
    rid = f"req-{uuid.uuid4().hex[:8]}"
    store.join_requests[rid] = JoinRequestRecord(rid, team_id, user_id, body.message)
    store.enqueue_outbox("team.join_requested", {
        "request_id": rid, "team_id": team_id, "team_name": team.name,
        "to": team.owner_id, "from": user_id, "from_name": store.usernames.get(user_id, user_id),
    })
    store.deliver_outbox()
    return {"id": rid, "team_id": team_id, "status": "pending"}


@app.get("/api/teams/{team_id}/join-requests")
def list_team_join_requests(team_id: str, user_id: str = Depends(current_user)):
    team = store.teams.get(team_id)
    if not team:
        raise HTTPException(404, detail="TEAM_NOT_FOUND")
    if team.owner_id != user_id:
        raise HTTPException(403, detail="FORBIDDEN")
    reqs = []
    for r in store.join_requests.values():
        if r.team_id != team_id:
            continue
        p = store.profiles.get(r.user_id)
        reqs.append({
            "id": r.id, "team_id": r.team_id, "user_id": r.user_id,
            "username": store.usernames.get(r.user_id, r.user_id),
            "college": p.person.college if p else "",
            "skills": list(p.person.skills.keys()) if p else [],
            "message": r.message, "status": r.status,
        })
    return {"requests": reqs}


@app.post("/api/join-requests/{request_id}/decline")
def decline_join_request(request_id: str, user_id: str = Depends(current_user)):
    req = store.join_requests.get(request_id)
    if not req or req.status != "pending":
        raise HTTPException(404, detail="REQUEST_NOT_FOUND")
    team = store.teams.get(req.team_id)
    if not team or team.owner_id != user_id:
        raise HTTPException(403, detail="FORBIDDEN")
    req.status = "declined"
    return {"id": request_id, "status": "declined"}


@app.post("/api/join-requests/{request_id}/accept")
async def accept_join_request(request_id: str, user_id: str = Depends(current_user)):
    if db.pool is not None:
        try:
            await pg_repo.pg_accept_join_request({"sub": user_id, "role": "authenticated"}, request_id)
            return {"accepted": True, "request_id": request_id}
        except Exception as exc:
            msg = str(exc)
            if "FORBIDDEN" in msg:
                raise HTTPException(403, detail=msg) from exc
            if "NOT_FOUND" in msg:
                raise HTTPException(404, detail=msg) from exc
            raise HTTPException(409, detail=msg) from exc
    try:
        res = await store.accept_join_request(request_id, user_id)
        store.deliver_outbox()
        return res
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc.args[0])) from exc
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc.args[0])) from exc


# ------------------------------------------------------------------ Messaging & Realtime

@app.get("/api/users/search")
async def search_users(
    q: str = Query("", max_length=100),
    real_only: bool = Query(False),
    user_id: str = Depends(current_user),
):
    """Search non-blocked users by @username handle, name, user ID, college, or skills."""
    if db.pool is not None:
        return {"users": await pg_repo.pg_search_users({"sub": user_id, "role": "authenticated"}, q)}
    return {"users": store.search_users(user_id, q, real_only=real_only)}


@app.post("/api/dm/requests", status_code=201)
async def create_dm_request(body: DmRequestCreate, user_id: str = Depends(current_user)):
    if db.pool is not None:
        try:
            cid = await pg_repo.pg_request_dm({"sub": user_id, "role": "authenticated"}, body.target_user_id, body.intro)
            return {"conversation_id": cid, "status": "pending"}
        except Exception as exc:
            raise HTTPException(403, detail=str(exc)) from exc
    try:
        conv = store.request_dm(user_id, body.target_user_id, body.intro)
        store.deliver_outbox()
        return {"conversation_id": conv.id, "status": conv.status}
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc.args[0])) from exc
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc.args[0])) from exc


@app.post("/api/dm/{conversation_id}/respond")
async def respond_dm_request(conversation_id: str, body: DmRespondRequest, user_id: str = Depends(current_user)):
    if db.pool is not None:
        try:
            await pg_repo.pg_respond_dm({"sub": user_id, "role": "authenticated"}, conversation_id, body.accept)
            return {"conversation_id": conversation_id, "status": "active" if body.accept else "declined"}
        except Exception as exc:
            raise HTTPException(403, detail=str(exc)) from exc
    try:
        conv = store.respond_dm(conversation_id, user_id, body.accept)
        store.deliver_outbox()
        return {"conversation_id": conv.id, "status": conv.status}
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc.args[0])) from exc
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc.args[0])) from exc


@app.get("/api/conversations")
async def list_conversations(user_id: str = Depends(current_user)):
    if db.pool is not None:
        return {"conversations": await pg_repo.pg_list_conversations({"sub": user_id, "role": "authenticated"}, user_id)}
    items = []
    for c in store.conversations.values():
        if user_id not in c.members:
            continue
        if any(store.social.is_blocked(user_id, m) for m in c.members if m != user_id):
            continue
        if c.kind == "dm":
            other = next((m for m in c.members if m != user_id), user_id)
            title = store.usernames.get(other, other)
        elif c.kind == "team" and c.team_id and c.team_id in store.teams:
            title = f"Team · {store.teams[c.team_id].name}"
        elif c.kind == "event" and c.event_id and c.event_id in store.event_engine.events:
            title = f"Event · {store.event_engine.events[c.event_id].title}"
        else:
            title = c.id
        msgs = store.messages.get(c.id, [])
        last_body = msgs[-1].body if msgs else ""
        items.append({
            "id": c.id, "kind": c.kind, "status": c.status, "title": title,
            "created_by": c.created_by,
            "is_incoming_request": c.kind == "dm" and c.status == "pending" and c.created_by != user_id,
            "members": [{"id": m, "username": store.usernames.get(m, m)} for m in sorted(c.members)],
            "event_id": c.event_id, "team_id": c.team_id,
            "last_message": last_body,
        })
    return {"conversations": items}


@app.get("/api/messages")
async def get_messages(conversation_id: str, after: int = Query(0, ge=0), user_id: str = Depends(current_user)):
    if db.pool is not None:
        msgs = await pg_repo.pg_get_messages({"sub": user_id, "role": "authenticated"}, conversation_id, after)
        return {"conversation_id": conversation_id, "status": "active", "messages": msgs}
    conv = store.conversations.get(conversation_id)
    if not conv or user_id not in conv.members:
        raise HTTPException(403, detail="FORBIDDEN")
    msgs = [
        {**m.__dict__, "sender_name": store.usernames.get(m.sender_id, m.sender_id)}
        for m in store.messages.get(conversation_id, []) if m.id > after
    ]
    return {"conversation_id": conversation_id, "status": conv.status, "messages": msgs}


@app.post("/api/messages", status_code=201)
async def post_message(body: MessageCreate, user_id: str = Depends(current_user)):
    if db.pool is not None:
        try:
            return await pg_repo.pg_send_message(
                {"sub": user_id, "role": "authenticated"},
                body.conversation_id, user_id, body.body, body.client_id,
            )
        except Exception as exc:
            raise HTTPException(403, detail=str(exc)) from exc
    try:
        msg = await store.send_message(body.conversation_id, user_id, body.body, body.client_id)
        return msg.__dict__
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc.args[0])) from exc


@app.websocket("/ws/{conversation_id}")
async def chat_ws(
    ws: WebSocket,
    conversation_id: str,
    token: str | None = Query(default=None),
    user_id: str = Query("u-demo"),
):
    resolved_uid = user_id
    if token:
        for secret in [os.getenv("SUPABASE_JWT_SECRET"), LOCAL_JWT_SECRET]:
            if not secret:
                continue
            try:
                resolved_uid = str(jwt.decode(token, secret, algorithms=["HS256"], options={"verify_aud": False})["sub"])
                break
            except jwt.PyJWTError:
                continue
    conv = store.conversations.get(conversation_id)
    if not conv or resolved_uid not in conv.members:
        await ws.close(code=4003)
        return
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=128)
    store.ws_rooms.setdefault(conversation_id, set()).add(q)
    try:
        async def writer():
            while True:
                evt = await q.get()
                await ws.send_json(evt)

        task = asyncio.create_task(writer())
        while True:
            await ws.receive_text()   # keepalive / typing frames
    except WebSocketDisconnect:
        pass
    finally:
        task.cancel()
        store.ws_rooms.get(conversation_id, set()).discard(q)


# ------------------------------------------------------------------ Safety & DPDP Privacy

@app.post("/api/safety/block/{target_user_id}", status_code=204)
async def block_user(target_user_id: str, user_id: str = Depends(current_user)):
    if db.pool is not None:
        await pg_repo.pg_block_user({"sub": user_id, "role": "authenticated"}, target_user_id)
        return
    store.block_user(user_id, target_user_id)
    await db.publish_sys_revoke(target_user_id)


@app.post("/api/safety/report", status_code=201)
def report_user(body: ReportCreate, user_id: str = Depends(current_user)):
    rec = {"id": uuid.uuid4().hex[:10], "reporter_id": user_id, **body.model_dump(),
           "created_at": datetime.now(timezone.utc).isoformat()}
    store.reports.append(rec)
    return rec


@app.post("/api/privacy/consent")
def update_consent(body: ConsentUpdate, user_id: str = Depends(current_user)):
    store.set_consent(user_id, body.purpose, body.granted, body.notice_version)
    return {"ok": True, "location_opt_in": store.location_opt_in.get(user_id, False)}


@app.post("/api/privacy/location")
async def update_location(body: LocationUpdate, user_id: str = Depends(current_user)):
    if db.pool is not None:
        try:
            await pg_repo.pg_set_location({"sub": user_id, "role": "authenticated"}, body.lat, body.lng)
            return {"ok": True}
        except Exception as exc:
            raise HTTPException(403, detail=str(exc)) from exc
    try:
        snapped = store.set_coarse_location(user_id, body.lat, body.lng)
        return {"coarse_lat": snapped[0], "coarse_lng": snapped[1]}
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc.args[0])) from exc


@app.get("/api/privacy/export")
async def export_my_data(user_id: str = Depends(current_user)):
    if db.pool is not None:
        return await pg_repo.pg_export_data({"sub": user_id, "role": "authenticated"})
    p = store.profiles[user_id]
    return {
        "user_id": user_id,
        "username": store.usernames.get(user_id, user_id),
        "skills": p.person.skills,
        "past_work_skills": p.past_work_skills,
        "coarse_location": store.coarse_location.get(user_id),
        "consents": store.consents.get(user_id, []),
        "notifications": store.notifications.get(user_id, []),
    }


# ------------------------------------------------------------------ JD Match & Feedback Loop

@app.post("/api/match/jd")
def jd_match_endpoint(body: JdMatchRequest, user_id: str = Depends(current_user)):
    reqs = parse_jd(body.jd_text, store.extractor)
    if body.skills is not None:
        skills = body.skills
    elif body.resume_text:
        counts = store.extractor.extract(body.resume_text)
        skills = {s: min(1.0, 0.65 + 0.15 * c) for s, c in counts.items()}
    else:
        skills = store.profiles[user_id].person.skills
    res = match_jd(skills, reqs, store.graph, max_gaps=body.max_gaps)
    return {
        "score": round(res.score, 4),
        "coverage": round(res.coverage, 4),
        "must_gate": round(res.must_gate, 4),
        "per_skill": [{"skill": s, "weight": round(w, 2), "cover": round(c, 2), "must": m}
                      for s, w, c, m in res.per_skill],
        "gaps": [
            {
                "skill": g.skill, "weight": round(g.weight, 2), "cover": round(g.cover, 2),
                "learn_cost": round(g.learn_cost, 2), "roi": round(g.roi, 3),
                "path": [{"skill": step.skill, "known": step.known} for step in g.path],
            }
            for g in res.gaps
        ],
    }


@app.post("/api/feedback/work-marker", status_code=201)
def record_work_marker(body: WorkMarkerCreate, _user: str = Depends(current_user)):
    ratings = {}
    for pair_key, score in body.ratings.items():
        if ":" in pair_key:
            a, b = pair_key.split(":", 1)
            ratings[(a, b)] = score
    marker = WorkMarker(body.event_id, body.event_kind, body.team_id, body.members,
                        body.skills_used, ratings, body.completed)
    apply_work_marker(marker, store.social, store.profiles)
    store.team_scorer.invalidate()
    return {"ok": True, "members_updated": len(body.members)}


@app.post("/api/feedback/outcome")
def record_feedback_outcome(body: FeedbackOutcomeIn, _user: str = Depends(current_user)):
    target = store.event_feedback if body.kind == "event" else store.team_feedback
    target.log_outcome(body.session_id, body.item_id, body.outcome)
    return {"ok": True}


@app.post("/api/feedback/retrain")
def retrain_weights(_user: str = Depends(current_user)):
    store.event_engine.w = learn_event_weights(store.event_engine.w, store.event_feedback)
    store.team_scorer.w = learn_team_weights(store.team_scorer.w, store.team_feedback)
    return {
        "event_weights": store.event_engine.w.__dict__,
        "team_weights": {k: getattr(store.team_scorer.w, k) for k in ("cov", "role", "goal", "social", "div")},
    }


# ------------------------------------------------------------------ Notifications & Outbox

@app.get("/api/notifications")
def get_notifications(user_id: str = Depends(current_user)):
    return {"notifications": store.notifications.get(user_id, [])}


@app.post("/api/outbox/process")
def process_outbox(_user: str = Depends(current_user)):
    return store.deliver_outbox()
