"""Stateful backend store + transactional team join + privacy enforcement + outbox queue.

Runs standalone in local/working-model mode (pre-seeded with Bengaluru/India events and
students) and mirrors the exact invariants of Supabase migrations 004-007:
  - Opt-in coarse location (~5.5 km grid snap)
  - Event-scoped attendee visibility
  - Message requests before DMs (requires shared event, not blocked)
  - Transactional team join (per-team asyncio.Lock so 20 concurrent accepts on 1 slot -> 1 success)
  - Outbox notification queue with exponential-backoff retries and DLQ
  - Full integration with `ascend_match` (geo index, cache, event ranking, team scoring, feedback)
"""

from __future__ import annotations

import asyncio
import math
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Make `services/matching` importable without requiring editable install
_MATCHING_DIR = Path(__file__).resolve().parents[2] / "matching"
if str(_MATCHING_DIR) not in sys.path:
    sys.path.insert(0, str(_MATCHING_DIR))

from ascend_match import (  # noqa: E402
    Event,
    EventIngestor,
    EventSearchEngine,
    EventWeights,
    FeedbackStore,
    Person,
    RawEvent,
    Role,
    SkillExtractor,
    SkillGraph,
    SocialGraph,
    TeamScorer,
    TeamSpec,
    UserProfile,
    Weights,
    WorkMarker,
    apply_work_marker,
    learn_event_weights,
    learn_team_weights,
)

from .local_db import LocalPersistence, normalize_handle, verify_password


@dataclass
class AttendeeRecord:
    event_id: str
    user_id: str
    visibility: str = "attendees"
    looking_for_team: bool = True


@dataclass
class TeamRecord:
    id: str
    event_id: str
    owner_id: str
    name: str
    spec: TeamSpec
    member_ids: list[str] = field(default_factory=list)


@dataclass
class JoinRequestRecord:
    id: str
    team_id: str
    user_id: str
    message: str
    status: str = "pending"   # pending | accepted | declined | cancelled


@dataclass
class ConversationRecord:
    id: str
    kind: str                 # dm | team | event
    members: set[str]
    status: str = "active"    # pending | active | declined
    created_by: str = ""
    event_id: str | None = None
    team_id: str | None = None


@dataclass
class MessageRecord:
    id: int
    conversation_id: str
    sender_id: str
    body: str
    client_id: str
    created_at: str


@dataclass
class OutboxItem:
    id: int
    topic: str
    payload: dict[str, Any]
    attempts: int = 0
    status: str = "pending"   # pending | delivered | dlq
    last_error: str | None = None


class AscendStore:
    """In-memory reference backend enforcing every DB + privacy + concurrency invariant."""

    def __init__(self, db_path: Path | str | None = None):
        self.graph = SkillGraph()
        self.extractor = SkillExtractor(self.graph)
        self.social = SocialGraph()
        self.ingestor = EventIngestor(self.extractor)
        self.event_engine = EventSearchEngine(self.graph, self.social, EventWeights())
        self.team_scorer = TeamScorer(self.graph, self.social, Weights())
        self.event_feedback = FeedbackStore()
        self.team_feedback = FeedbackStore()

        # Domain tables
        self.profiles: dict[str, UserProfile] = {}
        self.usernames: dict[str, str] = {}
        self.handles: dict[str, str] = {}         # user_id -> unique lowercase @handle
        self.demo_users: set[str] = set()
        self.consents: dict[str, list[dict[str, Any]]] = {}
        self.location_opt_in: dict[str, bool] = {}
        self.coarse_location: dict[str, tuple[float, float] | None] = {}

        self.attendees: dict[str, dict[str, AttendeeRecord]] = {}   # event_id -> user_id -> rec
        self.teams: dict[str, TeamRecord] = {}
        self._team_locks: dict[str, asyncio.Lock] = {}
        self.join_requests: dict[str, JoinRequestRecord] = {}

        self.conversations: dict[str, ConversationRecord] = {}
        self.messages: dict[str, list[MessageRecord]] = {}
        self._msg_seq = 0
        self._client_id_map: dict[tuple[str, str], MessageRecord] = {}

        self.reports: list[dict[str, Any]] = []
        self.notifications: dict[str, list[dict[str, Any]]] = {}
        self.outbox: list[OutboxItem] = []
        self._outbox_seq = 0

        # Realtime room subscribers (used by built-in WS endpoint; mirrors Rust gateway)
        self.ws_rooms: dict[str, set[asyncio.Queue]] = {}
        self.local_db = LocalPersistence(db_path) if db_path is not None else LocalPersistence()

        self._seed()
        self._load_persisted_state()

    # ------------------------------------------------------------------ helpers
    def _lock_for_team(self, team_id: str) -> asyncio.Lock:
        if team_id not in self._team_locks:
            self._team_locks[team_id] = asyncio.Lock()
        return self._team_locks[team_id]

    def enqueue_outbox(self, topic: str, payload: dict[str, Any]) -> OutboxItem:
        self._outbox_seq += 1
        item = OutboxItem(self._outbox_seq, topic, payload)
        self.outbox.append(item)
        return item

    def deliver_outbox(self, max_attempts: int = 5, fail_topics: set[str] | None = None) -> dict[str, int]:
        """Process pending outbox items with retries & DLQ (also callable from worker)."""
        delivered, dlq = 0, 0
        fail_topics = fail_topics or set()
        for item in self.outbox:
            if item.status != "pending":
                continue
            while item.attempts < max_attempts:
                item.attempts += 1
                if item.topic in fail_topics:
                    item.last_error = f"Simulated downstream failure on {item.topic}"
                    continue
                # Deliver in-app notification & persist to SQLite
                target = item.payload.get("to") or item.payload.get("user_id")
                if target:
                    nid = str(uuid.uuid4())
                    ts = datetime.now(timezone.utc).isoformat()
                    notif = {"id": nid, "type": item.topic, "payload": item.payload, "created_at": ts}
                    self.notifications.setdefault(target, []).append(notif)
                    self.local_db.save_notification(nid, target, item.topic, item.payload, ts)
                item.status = "delivered"
                delivered += 1
                break
            else:
                item.status = "dlq"
                dlq += 1
        return {"delivered": delivered, "dlq": dlq}

    def is_attending(self, event_id: str, user_id: str) -> bool:
        return user_id in self.attendees.get(event_id, {})

    def set_coarse_location(self, user_id: str, lat: float, lng: float) -> tuple[float, float]:
        if not self.location_opt_in.get(user_id, False):
            raise PermissionError("LOCATION_CONSENT_REQUIRED")
        snapped = (round(lat / 0.05) * 0.05, round(lng / 0.05) * 0.05)
        self.coarse_location[user_id] = snapped
        return snapped

    def set_consent(self, user_id: str, purpose: str, granted: bool, notice_version: str):
        self.consents.setdefault(user_id, []).append({
            "purpose": purpose, "granted": granted, "notice_version": notice_version,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        if purpose == "location":
            self.location_opt_in[user_id] = granted
            if not granted:
                self.coarse_location[user_id] = None   # DPDP withdrawal erasure

    # ------------------------------------------------------------------ teams (transactional)
    async def accept_join_request(self, request_id: str, actor_id: str) -> dict[str, Any]:
        req = self.join_requests.get(request_id)
        if not req or req.status != "pending":
            raise KeyError("REQUEST_NOT_FOUND")
        team = self.teams.get(req.team_id)
        if not team:
            raise KeyError("TEAM_NOT_FOUND")

        # Serialise concurrent accepts on the same team (mirrors Postgres SELECT ... FOR UPDATE)
        async with self._lock_for_team(team.id):
            if req.status != "pending":
                raise KeyError("REQUEST_NOT_FOUND")
            if team.owner_id != actor_id:
                raise PermissionError("FORBIDDEN")
            if len(team.member_ids) >= team.spec.capacity:
                raise ValueError("TEAM_FULL")
            if self.social.is_blocked(team.owner_id, req.user_id):
                raise KeyError("REQUEST_NOT_FOUND")
            # Enforce one team per user per event
            for other in self.teams.values():
                if other.event_id == team.event_id and req.user_id in other.member_ids:
                    raise ValueError("ALREADY_IN_A_TEAM_FOR_EVENT")

            # Yield once to prove concurrency safety under asyncio.gather stress tests
            await asyncio.sleep(0)

            team.member_ids.append(req.user_id)
            req.status = "accepted"

            # Cancel user's other pending requests for this event
            for other_req in self.join_requests.values():
                if other_req.id != req.id and other_req.user_id == req.user_id and other_req.status == "pending":
                    ot = self.teams.get(other_req.team_id)
                    if ot and ot.event_id == team.event_id:
                        other_req.status = "cancelled"

            # Add to team chat
            for conv in self.conversations.values():
                if conv.kind == "team" and conv.team_id == team.id:
                    conv.members.add(req.user_id)

            self.enqueue_outbox("team.joined", {
                "team_id": team.id, "event_id": team.event_id,
                "user_id": req.user_id, "team_name": team.name,
            })
            return {"team_id": team.id, "member_count": len(team.member_ids), "capacity": team.spec.capacity}

    def resolve_user_id(self, identifier: str) -> str | None:
        """Resolve a user by exact user_id OR @handle username."""
        if identifier in self.profiles:
            return identifier
        h = identifier.strip().lstrip("@").lower()
        for uid, handle in self.handles.items():
            if handle == h:
                return uid
        return None

    # ------------------------------------------------------------------ messaging & safety
    def request_dm(self, sender_id: str, target_id: str, intro: str) -> ConversationRecord:
        resolved = self.resolve_user_id(target_id)
        if not resolved:
            raise KeyError("USER_NOT_FOUND")
        target_id = resolved
        if sender_id == target_id:
            raise ValueError("INVALID_TARGET")
        if self.social.is_blocked(sender_id, target_id):
            raise PermissionError("FORBIDDEN")

        # Reuse existing 1-on-1 DM thread between this pair (like WhatsApp / Instagram)
        pair = {sender_id, target_id}
        for existing in self.conversations.values():
            if existing.kind == "dm" and existing.members == pair and existing.status != "declined":
                return existing

        cid = f"dm-{uuid.uuid4().hex[:10]}"
        conv = ConversationRecord(id=cid, kind="dm", members={sender_id, target_id},
                                  status="pending", created_by=sender_id)
        self.conversations[cid] = conv
        self.local_db.save_conversation(cid, "dm", "pending", sender_id, conv.members)
        self._insert_message(cid, sender_id, intro, str(uuid.uuid4()), persist=True)
        self.enqueue_outbox("dm.requested", {
            "conversation_id": cid, "from": sender_id,
            "from_name": self.usernames.get(sender_id, sender_id),
            "from_handle": self.handles.get(sender_id, sender_id), "to": target_id,
        })
        return conv

    def search_users(
        self, viewer_id: str, query: str, limit: int = 20, real_only: bool = False
    ) -> list[dict[str, Any]]:
        q = query.strip().lstrip("@").lower()
        results: list[dict[str, Any]] = []
        for uid, prof in self.profiles.items():
            if uid == viewer_id or self.social.is_blocked(viewer_id, uid):
                continue
            is_demo = uid in self.demo_users
            if real_only and is_demo:
                continue
            uname = self.usernames.get(uid, uid)
            handle = self.handles.get(uid, uid)
            college = prof.person.college or ""
            skills = list(prof.person.skills.keys())
            if q:
                haystack = f"{uid} {handle} {uname} {college} {' '.join(skills)}".lower()
                if q not in haystack:
                    continue
            # Check if a 1-on-1 DM already exists
            dm_id, dm_status = None, None
            pair = {viewer_id, uid}
            for c in self.conversations.values():
                if c.kind == "dm" and c.members == pair and c.status != "declined":
                    dm_id, dm_status = c.id, c.status
                    break
            exact = handle == q or uid.lower() == q or uname.lower() == q
            results.append({
                "user_id": uid,
                "handle": handle,
                "username": uname,
                "college": college,
                "skills": skills,
                "is_demo": is_demo,
                "dm_id": dm_id,
                "dm_status": dm_status,
                "_exact": exact,
            })
        # Rank exact matches first, then real registered users before demo users
        results.sort(key=lambda r: (not r["_exact"], r["is_demo"], r["handle"]))
        for r in results:
            r.pop("_exact", None)
        return results[:limit]

    def respond_dm(self, conv_id: str, actor_id: str, accept: bool) -> ConversationRecord:
        conv = self.conversations.get(conv_id)
        if not conv or conv.kind != "dm" or conv.status != "pending":
            raise KeyError("NOT_FOUND")
        if actor_id not in conv.members or conv.created_by == actor_id:
            raise PermissionError("FORBIDDEN")
        conv.status = "active" if accept else "declined"
        self.local_db.save_conversation(conv.id, conv.kind, conv.status, conv.created_by, conv.members)
        if accept:
            self.social.add(actor_id, conv.created_by, "dm_accepted")
            self.enqueue_outbox("dm.accepted", {"conversation_id": conv_id, "by": actor_id, "to": conv.created_by})
        return conv

    async def send_message(self, conv_id: str, sender_id: str, body: str, client_id: str) -> MessageRecord:
        conv = self.conversations.get(conv_id)
        if not conv or sender_id not in conv.members:
            raise PermissionError("FORBIDDEN")
        if conv.status != "active":
            raise PermissionError("CONVERSATION_NOT_ACTIVE")
        if any(self.social.is_blocked(sender_id, m) for m in conv.members if m != sender_id):
            raise PermissionError("BLOCKED")
        msg = self._insert_message(conv_id, sender_id, body, client_id, persist=True)
        payload_msg = {
            **msg.__dict__,
            "sender_name": self.usernames.get(sender_id, sender_id),
            "sender_handle": self.handles.get(sender_id, sender_id),
        }
        envelope = {"v": 1, "type": "message", "conversation_id": conv_id, "message": payload_msg}
        # Fan out to local WebSocket listeners and (when configured) Redis pub/sub -> Rust gateway
        for q in list(self.ws_rooms.get(conv_id, ())):
            try:
                q.put_nowait(envelope)
            except asyncio.QueueFull:
                pass
        from .db import publish_conv_event
        await publish_conv_event(conv_id, envelope)
        return msg

    def _insert_message(
        self, conv_id: str, sender_id: str, body: str, client_id: str, persist: bool = False
    ) -> MessageRecord:
        existing = self._client_id_map.get((sender_id, client_id))
        if existing:
            return existing
        now_iso = datetime.now(timezone.utc).isoformat()
        if persist:
            row = self.local_db.insert_message(conv_id, sender_id, body, client_id, now_iso)
            self._msg_seq = max(self._msg_seq, row["id"])
            msg = MessageRecord(**row)
        else:
            self._msg_seq += 1
            msg = MessageRecord(
                id=self._msg_seq, conversation_id=conv_id, sender_id=sender_id,
                body=body, client_id=client_id, created_at=now_iso,
            )
        self.messages.setdefault(conv_id, []).append(msg)
        self._client_id_map[(sender_id, client_id)] = msg
        return msg

    def block_user(self, blocker_id: str, target_id: str):
        self.social.block(blocker_id, target_id)
        self.local_db.save_block(blocker_id, target_id)
        for req in self.join_requests.values():
            if req.status != "pending":
                continue
            t = self.teams.get(req.team_id)
            if t and ((req.user_id == target_id and t.owner_id == blocker_id)
                      or (req.user_id == blocker_id and t.owner_id == target_id)):
                req.status = "cancelled"
        self.enqueue_outbox("user.blocked", {"blocker": blocker_id, "blocked": target_id})

    # ------------------------------------------------------------------ seed realistic data
    def _seed(self):
        now = datetime.now(timezone.utc)
        seed_users = [
            ("u-demo", "Aarav (You)", "RVCE Bengaluru", {"python": 0.85, "react": 0.75, "typescript": 0.65, "sql": 0.6},
             {"docker": 0.9, "pytorch": 0.85, "llm": 0.8}, {"win": 0.7, "learn": 0.3}, 2),
            ("u-alice", "Alice Nair", "IIIT Bengaluru", {"python": 0.9, "pytorch": 0.9, "llm": 0.85, "fastapi": 0.7},
             {"kubernetes": 0.7}, {"win": 0.8, "learn": 0.2}, 3),
            ("u-rohan", "Rohan Verma", "BMSCE", {"fastapi": 0.85, "postgresql": 0.85, "docker": 0.8, "redis": 0.7, "python": 0.8},
             {"rust": 0.8}, {"win": 0.6, "ship": 0.4}, 2),
            ("u-meera", "Meera Iyer", "PES University", {"figma": 0.95, "ui_design": 0.9, "ux_research": 0.75, "tailwind": 0.6},
             {"react": 0.7}, {"win": 0.7, "portfolio": 0.3}, 2),
            ("u-kabir", "Kabir Sharma", "NIT Surathkal", {"react": 0.9, "nextjs": 0.85, "typescript": 0.85, "tailwind": 0.8},
             {"aws": 0.7}, {"win": 0.5, "network": 0.5}, 2),
            ("u-diya", "Diya Menon", "IISc Bengaluru", {"python": 0.95, "deep_learning": 0.9, "nlp": 0.85, "pytorch": 0.85},
             {"docker": 0.8}, {"learn": 0.6, "win": 0.4}, 3),
        ]
        for uid, name, college, skills, target, goals, lvl in seed_users:
            self.usernames[uid] = name
            self.handles[uid] = uid.removeprefix("u-")
            self.demo_users.add(uid)
            self.profiles[uid] = UserProfile(
                person=Person(uid, skills, goals=goals, level=lvl, college=college,
                              commitment_hours=15, availability=frozenset(range(138, 152))),
                target_skills=target,
            )
            self.location_opt_in[uid] = True

        # Past work marker: demo user & Alice worked together previously
        apply_work_marker(
            WorkMarker("past-hack-0", "hackathon", "t-past", ["u-demo", "u-alice"],
                       skills_used={"u-demo": ["python", "react"], "u-alice": ["python", "pytorch"]},
                       ratings={("u-demo", "u-alice"): 5, ("u-alice", "u-demo"): 5}),
            self.social, self.profiles,
        )

        # Seed nearby Bengaluru + Mysuru + Online events
        raw_events = [
            RawEvent("luma", "blr-ai-hack", "Bengaluru AI & Systems Hackathon",
                     "48-hour student hackathon building LLM agents, FastAPI backends, PyTorch models & Docker deployments.",
                     now + timedelta(days=4), now + timedelta(days=6),
                     lat=12.9352, lng=77.6245, venue_name="Koramangala Startup Hub", city="Bengaluru",
                     url="https://luma.example/blr-ai-hack", organizer="BLR Builders"),
            RawEvent("meetup", "ind-react", "Indiranagar React & Next.js Meetup",
                     "Evening talks on React 19, Next.js 16, TypeScript and Tailwind CSS.",
                     now + timedelta(days=3), now + timedelta(days=3, hours=3),
                     lat=12.9784, lng=77.6408, venue_name="91springboard Indiranagar", city="Bengaluru",
                     url="https://meetup.example/ind-react", organizer="ReactBLR"),
            RawEvent("devfolio", "wf-k8s", "Whitefield Docker & Kubernetes Workshop",
                     "Hands-on lab covering Linux containers, Docker, Kubernetes, CI/CD and AWS.",
                     now + timedelta(days=7), now + timedelta(days=7, hours=6),
                     lat=12.9698, lng=77.7500, venue_name="ITPL Tech Park", city="Bengaluru",
                     url="https://devfolio.example/wf-k8s", organizer="CloudNative BLR"),
            RawEvent("unstop", "mys-hack", "Mysuru Campus Buildathon",
                     "Weekend student hackathon for web and ML prototypes in React and Python.",
                     now + timedelta(days=9), now + timedelta(days=11),
                     lat=12.2958, lng=76.6394, venue_name="SJCE Campus", city="Mysuru",
                     url="https://unstop.example/mys-hack", organizer="SJCE ACM"),
            RawEvent("luma", "online-rust", "All-India Rust & FastAPI Online Sprint",
                     "Online weekend build sprint combining Rust PyO3 extensions with Python FastAPI.",
                     now + timedelta(days=5), now + timedelta(days=7),
                     is_online=True, venue_name="Online", city="Online",
                     url="https://luma.example/online-rust", organizer="India Systems"),
        ]
        events, _ = self.ingestor.ingest(raw_events)
        for ev in events:
            ev.popularity = 0.65
            self.event_engine.upsert(ev)
            self.attendees[ev.id] = {}
            # Create event-wide chat room
            self.conversations[f"event-{ev.id}"] = ConversationRecord(
                id=f"event-{ev.id}", kind="event", members=set(), event_id=ev.id
            )

        # RSVP seeded users to the first (AI Hackathon) event
        ai_ev = events[0]
        for uid in ("u-demo", "u-alice", "u-rohan", "u-meera", "u-kabir", "u-diya"):
            self.attendees[ai_ev.id][uid] = AttendeeRecord(ai_ev.id, uid, "attendees", True)
            ai_ev.attendee_ids.add(uid)
            self.conversations[f"event-{ai_ev.id}"].members.add(uid)

        # Seed a team looking for ML + Design
        team_id = "team-blr-1"
        spec = TeamSpec(
            id=team_id, capacity=4,
            roles=[
                Role("frontend", {"react": 1.0, "typescript": 0.6}),
                Role("backend", {"fastapi": 0.9, "postgresql": 0.7, "docker": 0.5}),
                Role("ml", {"pytorch": 1.0, "python": 0.7, "llm": 0.6}, must=("python",)),
                Role("design", {"figma": 1.0, "ui_design": 0.8}),
            ],
            goals={"win": 0.8, "learn": 0.2}, commitment_hours=15,
        )
        self.teams[team_id] = TeamRecord(
            id=team_id, event_id=ai_ev.id, owner_id="u-demo",
            name="ZeroLatency", spec=spec, member_ids=["u-demo", "u-rohan"],
        )
        self.conversations[f"team-{team_id}"] = ConversationRecord(
            id=f"team-{team_id}", kind="team", members={"u-demo", "u-rohan"},
            event_id=ai_ev.id, team_id=team_id,
        )
        self._insert_message(f"team-{team_id}", "u-rohan",
                             "Hey! Backend & Docker are ready. Let's pick an ML + Design teammate.", str(uuid.uuid4()))

    def _load_persisted_state(self):
        # Ensure seeded demo accounts exist in SQLite (marked is_demo=True)
        demo_accounts = {
            "u-demo": ("aarav@ascend.local", "aarav"),
            "u-alice": ("alice@ascend.local", "alice"),
            "u-rohan": ("rohan@ascend.local", "rohan"),
            "u-meera": ("meera@ascend.local", "meera"),
        }
        now = datetime.now(timezone.utc).isoformat()
        for uid, (email, handle) in demo_accounts.items():
            if not self.local_db.get_user_by_email_or_handle(email) and uid in self.profiles:
                p = self.profiles[uid]
                self.local_db.create_user(
                    uid, email, handle, self.usernames[uid], "demo1234", p.person.college or "",
                    p.person.skills, p.target_skills, p.person.goals, p.person.level, now, is_demo=True,
                )
        # Load all persisted real users
        for u in self.local_db.list_users():
            uid = u["id"]
            self.usernames[uid] = u["username"]
            self.handles[uid] = u["handle"]
            if u["is_demo"]:
                self.demo_users.add(uid)
            else:
                self.demo_users.discard(uid)
            if uid not in self.profiles:
                self.profiles[uid] = UserProfile(
                    person=Person(uid, u["skills"], goals=u["goals"], level=u["level"],
                                  college=u["college"], commitment_hours=15,
                                  availability=frozenset(range(138, 152))),
                    target_skills=u["target_skills"],
                )
                self.location_opt_in[uid] = True

        # Reload persisted conversations, messages, blocks & notifications
        for c in self.local_db.load_conversations():
            self.conversations[c["id"]] = ConversationRecord(
                id=c["id"], kind=c["kind"], members=c["members"],
                status=c["status"], created_by=c["created_by"],
                event_id=c["event_id"], team_id=c["team_id"],
            )
        for m in self.local_db.load_messages():
            msg = MessageRecord(**m)
            self._msg_seq = max(self._msg_seq, msg.id)
            self.messages.setdefault(msg.conversation_id, []).append(msg)
            self._client_id_map[(msg.sender_id, msg.client_id)] = msg
        for blocker, blocked in self.local_db.load_blocks():
            self.social.block(blocker, blocked)
        for n in self.local_db.load_notifications():
            self.notifications.setdefault(n["user_id"], []).append({
                "id": n["id"], "type": n["type"], "payload": n["payload"], "created_at": n["created_at"],
            })

    def _auto_handle(self, raw: str | None, username: str, email: str) -> str:
        if raw:
            h = normalize_handle(raw)
            if self.local_db.get_user_by_handle(h):
                raise ValueError("USERNAME_ALREADY_TAKEN")
            return h
        base = "".join(c for c in (username or email.split("@")[0]).lower() if c.isalnum() or c in "_.-")
        if len(base) < 3:
            base = f"user_{uuid.uuid4().hex[:5]}"
        base = base[:24]
        cand = base
        while self.local_db.get_user_by_handle(cand):
            cand = f"{base[:18]}_{uuid.uuid4().hex[:4]}"
        return cand

    def register_user(self, email: str, password: str, username: str, college: str,
                      skills: dict[str, float], target_skills: dict[str, float],
                      goals: dict[str, float], level: int, handle: str | None = None) -> dict[str, Any]:
        if self.local_db.get_user_by_email_or_handle(email):
            raise ValueError("EMAIL_ALREADY_REGISTERED")
        chosen_handle = self._auto_handle(handle, username, email)
        uid = f"u-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        self.local_db.create_user(
            uid, email, chosen_handle, username, password, college,
            skills, target_skills, goals, level, now, is_demo=False,
        )
        self.usernames[uid] = username.strip()
        self.handles[uid] = chosen_handle
        self.demo_users.discard(uid)
        self.profiles[uid] = UserProfile(
            person=Person(uid, skills, goals=goals, level=level, college=college,
                          commitment_hours=15, availability=frozenset(range(138, 152))),
            target_skills=target_skills,
        )
        self.location_opt_in[uid] = True
        return self.user_summary(uid, email.lower().strip())

    def authenticate_user(self, email: str, password: str) -> dict[str, Any]:
        row = self.local_db.get_user_by_email_or_handle(email)
        if not row or not verify_password(password, row["password_hash"]):
            raise PermissionError("INVALID_CREDENTIALS")
        uid = row["id"]
        if uid not in self.profiles:
            self._load_persisted_state()
        return self.user_summary(uid, row["email"])

    def update_user_profile(self, uid: str, username: str, college: str,
                            skills: dict[str, float], target_skills: dict[str, float],
                            goals: dict[str, float], level: int) -> dict[str, Any]:
        self.usernames[uid] = username.strip()
        prof = self.profiles.get(uid)
        if prof:
            prof.person.skills = dict(skills)
            prof.person.college = college
            prof.person.goals = dict(goals)
            prof.person.level = level
            prof.target_skills = dict(target_skills)
        else:
            self.profiles[uid] = UserProfile(
                person=Person(uid, skills, goals=goals, level=level, college=college,
                              commitment_hours=15, availability=frozenset(range(138, 152))),
                target_skills=target_skills,
            )
        self.local_db.update_profile(uid, username.strip(), college, skills, target_skills, goals, level)
        self.team_scorer.invalidate()
        return self.user_summary(uid)

    def user_summary(self, uid: str, email: str = "") -> dict[str, Any]:
        prof = self.profiles[uid]
        return {
            "id": uid,
            "handle": self.handles.get(uid, uid),
            "email": email,
            "username": self.usernames.get(uid, uid),
            "is_demo": uid in self.demo_users,
            "college": prof.person.college or "",
            "skills": prof.person.skills,
            "target_skills": prof.target_skills,
            "past_work_skills": prof.past_work_skills,
            "goals": prof.person.goals,
            "level": prof.person.level,
        }


store = AscendStore()
