"""End-to-end integration tests for Ascend Connect API (privacy, concurrency, geo cache, chat, outbox, feedback)."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from pathlib import Path

# Isolate API tests on a fresh temporary SQLite DB so repeated runs are deterministic
os.environ["ASCEND_LOCAL_DB"] = str(Path(tempfile.mkdtemp(prefix="ascend_test_")) / "test.db")

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from app.store import store  # noqa: E402

client = TestClient(app)


def test_health_and_cached_nearby_search():
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"

    # 10 km from Bengaluru center -> Koramangala (~5.2 km) + Indiranagar (~5.1 km), NOT Whitefield (~16.8 km) or Mysuru
    r1 = client.get("/api/events/nearby", params={"lat": 12.9716, "lng": 77.5946, "radius_km": 10})
    assert r1.status_code == 200
    items1 = r1.json()["items"]
    assert len(items1) == 2
    assert all(it["distance_km"] <= 10.0 for it in items1)

    # Second query from nearby point inside the same geohash cell -> cache HIT
    r2 = client.get("/api/events/nearby", params={"lat": 12.9720, "lng": 77.5950, "radius_km": 8})
    assert r2.status_code == 200
    assert r2.json()["items"][0]["cache_status"] == "hit"


def test_event_scoped_attendees_and_block_privacy():
    events = client.get("/api/events/nearby", params={"radius_km": 200}).json()["items"]
    ai_event_id = next(e["id"] for e in events if "AI & Systems" in e["title"])

    # Outsider who hasn't RSVP'd cannot see attendee list
    r_out = client.get(f"/api/events/{ai_event_id}/attendees", headers={"X-User-Id": "u-outsider"})
    assert r_out.status_code == 403

    # Demo user is attending -> sees Alice
    r_in = client.get(f"/api/events/{ai_event_id}/attendees", headers={"X-User-Id": "u-demo"})
    assert r_in.status_code == 200
    ids = {a["user_id"] for a in r_in.json()["attendees"]}
    assert "u-alice" in ids

    # Block Kabir -> disappears from attendee list immediately
    assert client.post("/api/safety/block/u-kabir", headers={"X-User-Id": "u-demo"}).status_code == 204
    ids_after = {
        a["user_id"]
        for a in client.get(f"/api/events/{ai_event_id}/attendees", headers={"X-User-Id": "u-demo"}).json()["attendees"]
    }
    assert "u-kabir" not in ids_after


def test_transactional_team_join_20_concurrent_accepts_on_last_slot():
    events = client.get("/api/events/nearby", params={"radius_km": 200}).json()["items"]
    ev_id = next(e["id"] for e in events if "React" in e["title"])
    owner = "u-race-owner"
    client.post(f"/api/events/{ev_id}/rsvp", json={"visibility": "attendees"}, headers={"X-User-Id": owner})

    # Create a 2-slot team (owner occupies 1 slot -> ONLY 1 FREE SLOT LEFT)
    t_res = client.post(
        "/api/teams",
        json={"event_id": ev_id, "name": "RaceTeam", "capacity": 2,
              "roles": [{"name": "dev", "skills": {"python": 1.0}, "count": 2}]},
        headers={"X-User-Id": owner},
    )
    assert t_res.status_code == 201
    team_id = t_res.json()["id"]

    # 20 different attendees request to join
    req_ids = []
    for i in range(20):
        uid = f"u-racer-{i}"
        client.post(f"/api/events/{ev_id}/rsvp", json={"visibility": "attendees"}, headers={"X-User-Id": uid})
        rq = client.post(f"/api/teams/{team_id}/join-requests", json={"message": "pick me"},
                         headers={"X-User-Id": uid})
        assert rq.status_code == 201
        req_ids.append(rq.json()["id"])

    # Fire all 20 accepts concurrently against the single free slot
    async def run_race():
        tasks = [store.accept_join_request(rid, owner) for rid in req_ids]
        return await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(run_race())
    successes = [r for r in results if isinstance(r, dict)]
    full_errors = [r for r in results if isinstance(r, ValueError) and str(r) == "TEAM_FULL"]

    assert len(successes) == 1
    assert len(full_errors) == 19
    assert len(store.teams[team_id].member_ids) == 2


def test_dm_request_gate_and_idempotent_messages():
    # u-demo requests DM with u-meera (both attend AI Hackathon)
    r = client.post("/api/dm/requests", json={"target_user_id": "u-meera", "intro": "Want to team up?"},
                    headers={"X-User-Id": "u-demo"})
    assert r.status_code == 201
    cid = r.json()["conversation_id"]
    assert r.json()["status"] == "pending"

    # Cannot send regular messages while still pending
    r_blocked = client.post("/api/messages",
                            json={"conversation_id": cid, "body": "spam", "client_id": str(uuid.uuid4())},
                            headers={"X-User-Id": "u-demo"})
    assert r_blocked.status_code == 403

    # Meera accepts -> conversation becomes active
    assert client.post(f"/api/dm/{cid}/respond", json={"accept": True},
                       headers={"X-User-Id": "u-meera"}).json()["status"] == "active"

    # Send with same client_id twice -> idempotent (returns same message id)
    cid_key = str(uuid.uuid4())
    m1 = client.post("/api/messages", json={"conversation_id": cid, "body": "Awesome!", "client_id": cid_key},
                     headers={"X-User-Id": "u-demo"}).json()
    m2 = client.post("/api/messages", json={"conversation_id": cid, "body": "Awesome!", "client_id": cid_key},
                     headers={"X-User-Id": "u-demo"}).json()
    assert m1["id"] == m2["id"]


def test_dpdp_consent_coarse_location_and_outbox_dlq():
    uid = "u-privacy-test"
    # Without opt-in -> rejected
    assert client.post("/api/privacy/location", json={"lat": 12.9716, "lng": 77.5946},
                       headers={"X-User-Id": uid}).status_code == 403
    # Grant consent -> snapped to 0.05 deg (~5.5 km) grid
    client.post("/api/privacy/consent", json={"purpose": "location", "granted": True}, headers={"X-User-Id": uid})
    loc = client.post("/api/privacy/location", json={"lat": 12.9716, "lng": 77.5946},
                      headers={"X-User-Id": uid}).json()
    assert loc["coarse_lat"] == pytest.approx(12.95, abs=0.05)
    # Withdraw consent -> location erased
    client.post("/api/privacy/consent", json={"purpose": "location", "granted": False}, headers={"X-User-Id": uid})
    exp = client.get("/api/privacy/export", headers={"X-User-Id": uid}).json()
    assert exp["coarse_location"] is None

    # Outbox retries & DLQ verification
    store.enqueue_outbox("test.fail", {"to": uid})
    stats = store.deliver_outbox(max_attempts=5, fail_topics={"test.fail"})
    assert stats["dlq"] >= 1


def test_jd_match_and_feedback_retrain_endpoints():
    r = client.post("/api/match/jd", json={
        "jd_text": "Requirements:\n- Strong Python and PyTorch\n- Must know Docker\nNice to have:\n- Kubernetes"
    })
    assert r.status_code == 200
    data = r.json()
    assert 0 <= data["score"] <= 1
    assert any(g["skill"] == "docker" for g in data["gaps"])

    rt = client.post("/api/feedback/retrain")
    assert rt.status_code == 200
    assert abs(sum(rt.json()["event_weights"].values()) - 1.0) < 1e-5


def test_internal_gateway_can_join_authorization():
    # u-demo is a member of team-team-blr-1 -> allowed
    ok = client.get("/internal/conversations/team-team-blr-1/can-join", headers={"X-User-Id": "u-demo"})
    assert ok.status_code == 200 and ok.json()["allowed"] is True
    # outsider -> forbidden
    denied = client.get("/internal/conversations/team-team-blr-1/can-join", headers={"X-User-Id": "u-outsider"})
    assert denied.status_code == 403


def test_two_real_users_register_form_team_and_chat():
    # Two real users register with unique emails & passwords (JWT auth)
    e_a = f"shree-{uuid.uuid4().hex[:6]}@example.com"
    e_b = f"ananya-{uuid.uuid4().hex[:6]}@example.com"
    reg_a = client.post("/api/auth/register", json={
        "email": e_a, "password": "secret123", "username": "Shree", "college": "RVCE",
        "skills": {"react": 0.9, "typescript": 0.8},
    })
    reg_b = client.post("/api/auth/register", json={
        "email": e_b, "password": "secret123", "username": "Ananya", "college": "IIITB",
        "skills": {"python": 0.9, "pytorch": 0.9, "docker": 0.8},
    })
    assert reg_a.status_code == 201 and reg_b.status_code == 201
    tok_a, uid_a = reg_a.json()["token"], reg_a.json()["user"]["id"]
    tok_b, uid_b = reg_b.json()["token"], reg_b.json()["user"]["id"]
    h_a = {"Authorization": f"Bearer {tok_a}"}
    h_b = {"Authorization": f"Bearer {tok_b}"}

    # Verify login works with the registered password
    assert client.post("/api/auth/login", json={"email": e_a, "password": "secret123"}).status_code == 200
    assert client.post("/api/auth/login", json={"email": e_a, "password": "wrong"}).status_code == 401

    # Both RSVP to the Bengaluru AI Hackathon
    evs = client.get("/api/events/nearby", params={"radius_km": 50}, headers=h_a).json()["items"]
    ev_id = evs[0]["id"]
    assert client.post(f"/api/events/{ev_id}/rsvp", json={"visibility": "attendees"}, headers=h_a).status_code == 200
    assert client.post(f"/api/events/{ev_id}/rsvp", json={"visibility": "attendees"}, headers=h_b).status_code == 200

    # Shree creates a team; Ananya requests to join; Shree sees pending request & accepts
    t = client.post("/api/teams", json={
        "event_id": ev_id, "name": "RealCollab", "capacity": 3,
        "roles": [{"name": "fe", "skills": {"react": 1.0}}, {"name": "ml", "skills": {"pytorch": 1.0, "python": 0.8}}],
    }, headers=h_a).json()
    jr = client.post(f"/api/teams/{t['id']}/join-requests", json={"message": "ML dev here!"}, headers=h_b).json()

    inbox = client.get(f"/api/teams/{t['id']}/join-requests", headers=h_a).json()["requests"]
    assert any(r["id"] == jr["id"] and r["username"] == "Ananya" for r in inbox)

    acc = client.post(f"/api/join-requests/{jr['id']}/accept", headers=h_a)
    assert acc.status_code == 200 and acc.json()["member_count"] == 2

    # Both can now exchange messages in the team chat & see real sender names
    conv_id = t["conversation_id"]
    m1 = client.post("/api/messages", json={"conversation_id": conv_id, "body": "Welcome Ananya!", "client_id": str(uuid.uuid4())}, headers=h_a)
    m2 = client.post("/api/messages", json={"conversation_id": conv_id, "body": "Excited to build!", "client_id": str(uuid.uuid4())}, headers=h_b)
    assert m1.status_code == 201 and m2.status_code == 201
    hist = client.get("/api/messages", params={"conversation_id": conv_id}, headers=h_b).json()["messages"]
    assert [m["sender_name"] for m in hist] == ["Shree", "Ananya"]

    # Ananya received the team.joined notification automatically
    notifs_b = client.get("/api/notifications", headers=h_b).json()["notifications"]
    assert any(n["type"] == "team.joined" for n in notifs_b)

    # Search by exact User ID and send a 1-on-1 DM request directly
    found = client.get("/api/users/search", params={"q": uid_b}, headers=h_a).json()["users"]
    assert len(found) == 1 and found[0]["user_id"] == uid_b
    dm = client.post("/api/dm/requests", json={"target_user_id": uid_b, "intro": "Hey via User ID!"}, headers=h_a)
    assert dm.status_code == 201 and dm.json()["status"] == "pending"
    dm_cid = dm.json()["conversation_id"]
    # Ananya sees it as an incoming request, accepts, and both chat 1-on-1
    convs_b = client.get("/api/conversations", headers=h_b).json()["conversations"]
    assert any(c["id"] == dm_cid and c["is_incoming_request"] for c in convs_b)
    assert client.post(f"/api/dm/{dm_cid}/respond", json={"accept": True}, headers=h_b).json()["status"] == "active"
    assert client.post("/api/messages", json={"conversation_id": dm_cid, "body": "Hi Shree!", "client_id": str(uuid.uuid4())}, headers=h_b).status_code == 201


def test_real_username_search_and_sqlite_restart_persistence(tmp_path):
    """Prove real users, @handles, DM requests and chat history survive a full server restart."""
    from app.store import AscendStore

    db_file = tmp_path / "real_users.db"
    s1 = AscendStore(db_path=db_file)
    u1 = s1.register_user("u1@real.io", "pass1234", "Shree Real", "RVCE", {"react": 0.9}, {}, {"win": 1.0}, 2, handle="shree_real")
    u2 = s1.register_user("u2@real.io", "pass1234", "Ananya Real", "IIITB", {"python": 0.9}, {}, {"win": 1.0}, 2, handle="ananya_real")

    # real_only=True excludes all demo/simulated accounts
    hits = s1.search_users(u1["id"], "ananya", real_only=True)
    assert len(hits) == 1 and hits[0]["handle"] == "ananya_real" and hits[0]["is_demo"] is False
    assert all(not h["is_demo"] for h in s1.search_users(u1["id"], "", real_only=True))

    # Send DM request using @handle, accept, and exchange messages
    conv = s1.request_dm(u1["id"], "@ananya_real", "Hey Ananya!")
    assert conv.status == "pending"
    s1.respond_dm(conv.id, u2["id"], True)
    asyncio.run(s1.send_message(conv.id, u2["id"], "Hey Shree, real chat works!", str(uuid.uuid4())))

    # Simulate full server restart with a brand-new AscendStore reading the same SQLite DB
    s2 = AscendStore(db_path=db_file)
    assert s2.authenticate_user("@shree_real", "pass1234")["id"] == u1["id"]
    assert s2.authenticate_user("@ananya_real", "pass1234")["id"] == u2["id"]
    assert conv.id in s2.conversations and s2.conversations[conv.id].status == "active"
    bodies = [m.body for m in s2.messages[conv.id]]
    assert bodies == ["Hey Ananya!", "Hey Shree, real chat works!"]
