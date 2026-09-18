"""End-to-end integration tests for Ascend Connect API (privacy, concurrency, geo cache, chat, outbox, feedback)."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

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
