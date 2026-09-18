from datetime import datetime, timedelta, timezone

from ascend_match import (
    EventIngestor,
    EventSearchEngine,
    EventWeights,
    FeedbackStore,
    Person,
    RawEvent,
    UserProfile,
    WorkMarker,
    apply_work_marker,
    learn_event_weights,
    parse_ical_events,
    parse_jsonld_events,
)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BLR = (12.9716, 77.5946)          # Bengaluru center
KORAMANGALA = (12.9352, 77.6245)  # ~5.2 km from center
WHITEFIELD = (12.9698, 77.7500)   # ~16.8 km from center
MYSURU = (12.2958, 76.6394)       # ~128 km from center


JSONLD_HTML = """
<html><head>
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Event",
  "name": "Bengaluru AI & PyTorch Hackathon",
  "description": "48-hour hackathon building LLM and RAG apps with Python and FastAPI.",
  "startDate": "2026-12-22T09:00:00Z",
  "endDate": "2026-12-24T18:00:00Z",
  "url": "https://luma.example/blr-ai-hack",
  "location": {
    "@type": "Place",
    "name": "Koramangala Startup Hub",
    "address": {"addressLocality": "Bengaluru"},
    "geo": {"latitude": 12.9352, "longitude": 77.6245}
  }
}
</script></head></html>
"""

ICAL_FEED = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:devfolio-991
SUMMARY:Bengaluru AI PyTorch Hackathon 2026
DESCRIPTION:Build LLM apps in Python, PyTorch and Docker over the weekend.
DTSTART:20261222T093000Z
DTEND:20261224T180000Z
GEO:12.9360;77.6250
LOCATION:Koramangala Hub, Bengaluru
URL:https://devfolio.example/blr-ai-hack
END:VEVENT
END:VCALENDAR
"""


def test_parse_and_dedupe_across_sources(extractor):
    raw_a = parse_jsonld_events(JSONLD_HTML, source="luma")
    raw_b = parse_ical_events(ICAL_FEED, source="devfolio")
    assert len(raw_a) == 1 and len(raw_b) == 1

    ing = EventIngestor(extractor)
    _, merged1 = ing.ingest(raw_a)
    _, merged2 = ing.ingest(raw_b)
    assert merged1 == 0 and merged2 == 1
    assert len(ing.events) == 1

    ev = next(iter(ing.events.values()))
    assert ev.kind == "hackathon"
    assert set(ev.sources) == {"luma", "devfolio"}
    # Skills merged from both sources (FastAPI from Luma + Docker from Devfolio)
    assert {"python", "pytorch", "llm", "fastapi", "docker"} <= set(ev.skills)


def test_cached_nearby_search_respects_user_radius_limit(graph, social, extractor):
    ing = EventIngestor(extractor)
    evs, _ = ing.ingest([
        RawEvent("s", "1", "Koramangala React Meetup", "React TypeScript", NOW + timedelta(days=5),
                 lat=KORAMANGALA[0], lng=KORAMANGALA[1]),
        RawEvent("s", "2", "Whitefield PyTorch Workshop", "Python PyTorch", NOW + timedelta(days=6),
                 lat=WHITEFIELD[0], lng=WHITEFIELD[1]),
        RawEvent("s", "3", "Mysuru Hackathon", "React Python", NOW + timedelta(days=7),
                 lat=MYSURU[0], lng=MYSURU[1]),
        RawEvent("s", "4", "Global Online LLM Hack", "LLM Python", NOW + timedelta(days=4),
                 is_online=True),
    ])
    engine = EventSearchEngine(graph, social)
    for e in evs:
        engine.upsert(e)

    user = UserProfile(Person("u1", {"react": 0.9, "python": 0.8}))

    # User sets 10 km limit -> only Koramangala (~5.2 km), cache miss first time
    r1 = engine.search(user, *BLR, radius_km=10.0, now=NOW)
    assert len(r1) == 1 and "Koramangala" in r1[0].event.title
    assert r1[0].cache_status == "miss"

    # Nearby user (same geohash cell) querying with 8 km limit -> cache HIT, still exact filter!
    r2 = engine.search(user, BLR[0] + 0.0005, BLR[1] + 0.0005, radius_km=8.0, now=NOW)
    assert len(r2) == 1 and r2[0].cache_status == "hit"

    # User widens limit to 20 km -> Whitefield now included; Mysuru still excluded
    r3 = engine.search(user, *BLR, radius_km=20.0, now=NOW)
    titles = {h.event.title for h in r3}
    assert "Koramangala React Meetup" in titles and "Whitefield PyTorch Workshop" in titles
    assert "Mysuru Hackathon" not in titles

    # Opt-in online events
    r4 = engine.search(user, *BLR, radius_km=10.0, include_online=True, now=NOW)
    assert any(h.event.is_online for h in r4)


def test_personalised_ranking_uses_past_work_growth_and_connections(graph, social, extractor):
    ing = EventIngestor(extractor)
    evs, _ = ing.ingest([
        RawEvent("s", "fe", "Frontend React Meetup", "React TypeScript Tailwind", NOW + timedelta(days=5),
                 lat=KORAMANGALA[0], lng=KORAMANGALA[1]),
        RawEvent("s", "ml", "PyTorch & Docker Workshop", "Python PyTorch Docker", NOW + timedelta(days=5),
                 lat=KORAMANGALA[0], lng=KORAMANGALA[1]),
    ])
    by_src = {next(iter(e.sources.values())): e for e in evs}
    by_src["ml"].attendee_ids.add("alice")

    engine = EventSearchEngine(graph, social)
    for e in evs:
        engine.upsert(e)

    bob = UserProfile(
        person=Person("bob", {"python": 0.8}),
        target_skills={"docker": 1.0, "pytorch": 0.9},   # wants to learn Docker & PyTorch
    )
    # Record a work marker: bob & alice built a hackathon project together using PyTorch and rated 5/5
    apply_work_marker(
        WorkMarker("prev-hack", "hackathon", "t1", ["bob", "alice"],
                   skills_used={"bob": ["python", "pytorch"]},
                   ratings={("bob", "alice"): 5, ("alice", "bob"): 5}),
        social,
        {"bob": bob},
    )

    hits = engine.search(bob, *BLR, radius_km=15.0, now=NOW)
    assert hits[0].event.title == "PyTorch & Docker Workshop"
    assert any("connection" in r for r in hits[0].reasons)
    assert "pytorch" in bob.past_work_skills


def test_feedback_weight_learning_shifts_weights():
    store = FeedbackStore()
    prior = EventWeights()
    # Simulate 25 sessions where users consistently RSVP to events with high `social` over high `popularity`
    for s in range(25):
        sid = f"q{s}"
        store.log_impression(sid, "social_ev", {"skill_fit": 0.5, "growth_fit": 0.2, "social": 0.9,
                                                "distance": 0.6, "timing": 0.7, "kind": 0.5, "popularity": 0.1})
        store.log_impression(sid, "popular_ev", {"skill_fit": 0.5, "growth_fit": 0.2, "social": 0.0,
                                                 "distance": 0.6, "timing": 0.7, "kind": 0.5, "popularity": 0.95})
        store.log_outcome(sid, "social_ev", "rsvped")
        store.log_outcome(sid, "popular_ev", "dismissed")

    learned = learn_event_weights(prior, store)
    assert learned.social > prior.social
    assert learned.popularity < prior.popularity
    assert abs(learned.as_array().sum() - 1.0) < 1e-6
    assert (learned.as_array() >= 0.02 - 1e-9).all()
