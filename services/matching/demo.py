"""End-to-end demo + baseline timings (the numbers the Rust port must beat).

Run:  python demo.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
import time

from ascend_match import (EventIngestor, EventSearchEngine, EventWeights, FeedbackStore, Person,
                          RawEvent, Role, SkillExtractor, SkillGraph, SocialGraph, TeamScorer,
                          TeamSpec, UserProfile, WorkMarker, apply_work_marker, auto_form,
                          learn_event_weights, match_jd, parse_jd)

ARCHETYPES = {
    "frontend": {"react": 0.9, "typescript": 0.7, "tailwind": 0.6, "nextjs": 0.5},
    "backend": {"fastapi": 0.8, "postgresql": 0.8, "docker": 0.6, "python": 0.8},
    "node": {"nodejs": 0.9, "express": 0.8, "mongodb": 0.7, "javascript": 0.9},
    "ml": {"python": 0.9, "pytorch": 0.8, "numpy": 0.8, "deep_learning": 0.6},
    "nlp": {"python": 0.8, "nlp": 0.8, "llm": 0.8},
    "design": {"figma": 0.9, "ui_design": 0.8, "ux_research": 0.5},
    "mobile": {"flutter": 0.8, "react_native": 0.6},
    "devops": {"docker": 0.9, "kubernetes": 0.7, "aws": 0.7, "linux": 0.8},
}
GOALS = [{"win": 1.0}, {"learn": 1.0}, {"win": 0.6, "portfolio": 0.4}, {"learn": 0.5, "network": 0.5}]


def synth_people(n: int, rng: random.Random) -> list[Person]:
    people = []
    for i in range(n):
        arch = rng.choice(list(ARCHETYPES))
        skills = {s: min(1.0, max(0.2, lvl + rng.uniform(-0.25, 0.15))) for s, lvl in ARCHETYPES[arch].items()}
        if rng.random() < 0.4:                       # some cross-skills
            extra = rng.choice(list(ARCHETYPES))
            s, lvl = rng.choice(list(ARCHETYPES[extra].items()))
            skills[s] = max(skills.get(s, 0), lvl * 0.6)
        start = rng.choice([18, 20, 42, 66, 90, 114])
        people.append(Person(
            id=f"{arch}-{i}", skills=skills, goals=rng.choice(GOALS),
            commitment_hours=rng.choice([5, 10, 15, 20]),
            availability=frozenset(range(start, start + rng.choice([6, 10, 20]))) | frozenset(range(138, 150)),
            level=rng.randint(0, 4), college=f"college-{rng.randint(0, 9)}",
            preferred_roles=(rng.choice(["frontend", "backend", "ml", "design"]),) if rng.random() < 0.5 else (),
            pending_requests=rng.choice([0, 0, 0, 1, 3, 12]),
        ))
    return people


def synth_social(people: list[Person], rng: random.Random) -> SocialGraph:
    g = SocialGraph()
    ids = [p.id for p in people]
    for _ in range(len(people) * 2):
        a, b = rng.sample(ids, 2)
        g.add(a, b, rng.choice(["teammate", "teammate_rated_high", "dm_accepted", "co_attended"]),
              age_days=rng.uniform(0, 365))
    for _ in range(len(people) // 20):
        g.block(*rng.sample(ids, 2))
    return g


HACKATHON = TeamSpec(
    "hack", 4,
    roles=[
        Role("frontend", {"react": 1.0, "typescript": 0.6, "tailwind": 0.3}),
        Role("backend", {"fastapi": 0.7, "postgresql": 0.7, "docker": 0.4, "nodejs": 0.4}),
        Role("ml", {"pytorch": 0.9, "python": 0.7, "llm": 0.5}, must=("python",)),
        Role("design", {"figma": 1.0, "ui_design": 0.7}),
    ],
    goals={"win": 0.8, "learn": 0.2}, commitment_hours=15, min_overlap_hours=8,
)

JD = """Machine Learning Engineer (Intern)
Requirements:
- Strong Python and PyTorch
- Experience with NLP or LLMs (RAG, LangChain)
- Must be comfortable with Docker
- SQL
Nice to have:
- AWS, Kubernetes, FastAPI
"""


def timeit(fn, repeat=5):
    best = float("inf")
    for _ in range(repeat):
        t = time.perf_counter(); fn(); best = min(best, time.perf_counter() - t)
    return best * 1000


def main():
    rng = random.Random(7)
    t0 = time.perf_counter()
    graph = SkillGraph()
    print(f"Skill graph: {graph.n} skills, kernel built in {(time.perf_counter() - t0) * 1000:.1f} ms")
    extractor = SkillExtractor(graph)

    # ---------------- Resume <-> JD
    print("\n=== Resume <-> JD match (no LLM) ===")
    reqs = parse_jd(JD, extractor)
    print("Parsed requirements:", ", ".join(f"{r.skill}{'*' if r.must else ''}({r.weight:.2f})"
                                            for r in sorted(reqs, key=lambda r: -r.weight)))
    student = {"python": 0.9, "numpy": 0.8, "pandas": 0.7, "scikit_learn": 0.6, "linux": 0.6, "flask": 0.5}
    res = match_jd(student, reqs, graph)
    print(f"Score {res.score:.2f}  (coverage {res.coverage:.2f} x must-gate {res.must_gate:.2f})")
    print("Skills to add (ROI order):")
    for g in res.gaps:
        path = " -> ".join(("[" + s.skill + "]") if s.known else s.skill for s in g.path)
        print(f"  {g.skill:<16} cover {g.cover:.2f}  cost {g.learn_cost:.1f}  ROI {g.roi:.2f}   path: {path}")

    # ---------------- Team suggestions
    people = synth_people(300, rng)
    social = synth_social(people, rng)
    scorer = TeamScorer(graph, social)
    team = [p for p in people if p.id.startswith("frontend")][:1] + [p for p in people if p.id.startswith("design")][:1]
    pool = [p for p in people if p not in team]
    print(f"\n=== Suggestions for team {[p.id for p in team]} (needs backend + ml) ===")
    for s in scorer.suggest(HACKATHON, team, pool, k=5):
        print(f"  {s.person_id:<12} score {s.score:.3f}  delta {s.delta:+.3f}  team_fit {s.team_fit:.2f} "
              f"cand_fit {s.candidate_fit:.2f}  role={s.role}")
        print(f"      - " + "; ".join(s.reasons))

    ms = timeit(lambda: scorer.suggest(HACKATHON, team, pool, k=10))
    print(f"\nsuggest() over {len(pool)} candidates: {ms:.1f} ms (Python baseline)")

    # ---------------- Auto formation
    solo = people[:120]
    t = time.perf_counter()
    fr = auto_form(solo, scorer, HACKATHON, time_budget_ms=500)
    dt = (time.perf_counter() - t) * 1000
    print(f"\n=== Auto-formed {len(fr.teams)} teams from {len(solo)} solo attendees in {dt:.0f} ms ===")
    print(f"objective greedy {fr.greedy_objective:.3f} -> after local search {fr.objective:.3f} "
          f"({fr.swaps} accepted moves); unassigned {len(fr.unassigned)}")
    for ft in sorted(fr.teams, key=lambda t: -t.utility)[:3]:
        bd = scorer.evaluate(ft.spec, ft.members)
        print(f"  F={ft.utility:.3f}  cov={bd.cov:.2f} role={bd.role:.2f} goal={bd.goal:.2f} "
              f"social={bd.social:.2f} div={bd.div:.2f} :: {bd.assignment}")

    # ---------------- Event ingestion + cached geo search + work markers + feedback
    print("\n=== Nearby events (user radius limit + geohash cache + work markers) ===")
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    ing = EventIngestor(extractor)
    raw_batch = [
        RawEvent("luma", "e1", "Bengaluru AI & PyTorch Hackathon", "Python PyTorch LLM RAG FastAPI",
                 now + timedelta(days=5), lat=12.9352, lng=77.6245, venue_name="Koramangala"),
        RawEvent("devfolio", "d1", "Bengaluru AI PyTorch Hackathon 2026", "Python PyTorch Docker LLM",
                 now + timedelta(days=5, minutes=30), lat=12.9360, lng=77.6250, venue_name="Koramangala"),
        RawEvent("meetup", "e2", "Indiranagar React & Next.js Meetup", "React Next.js TypeScript Tailwind",
                 now + timedelta(days=4), lat=12.9784, lng=77.6408, venue_name="Indiranagar"),
        RawEvent("luma", "e3", "Whitefield Kubernetes & Docker Workshop", "Docker Kubernetes AWS Linux",
                 now + timedelta(days=8), lat=12.9698, lng=77.7500, venue_name="Whitefield"),
        RawEvent("unstop", "e4", "Mysuru Student Hackathon", "Python React",
                 now + timedelta(days=6), lat=12.2958, lng=76.6394, venue_name="Mysuru"),
    ]
    evs, merged = ing.ingest(raw_batch)
    print(f"Ingested {len(raw_batch)} raw records -> {len(ing.events)} unique events ({merged} merged duplicate)")

    ev_engine = EventSearchEngine(graph, social)
    for ev in ing.events.values():
        ev_engine.upsert(ev)
    # Mark a past teammate attending the AI hackathon
    ai_ev = next(e for e in ing.events.values() if "PyTorch" in e.title)
    ai_ev.attendee_ids.add("alice")

    bob = UserProfile(
        person=Person("bob", {"python": 0.85, "react": 0.5}),
        target_skills={"docker": 0.9, "llm": 0.8},
    )
    apply_work_marker(
        WorkMarker("prev-1", "hackathon", "t-prev", ["bob", "alice"],
                   skills_used={"bob": ["python", "pytorch"]},
                   ratings={("bob", "alice"): 5, ("alice", "bob"): 5}),
        social, {"bob": bob},
    )

    hits1 = ev_engine.search(bob, 12.9716, 77.5946, radius_km=20.0, now=now)
    hits2 = ev_engine.search(bob, 12.9720, 77.5950, radius_km=15.0, now=now)
    print(f"Query 1 (20 km): {len(hits1)} events, cache={hits1[0].cache_status} | "
          f"Query 2 (15 km, nearby user): {len(hits2)} events, cache={hits2[0].cache_status}")
    for h in hits1:
        print(f"  {h.event.title:<42} score={h.score:.3f}  {h.distance_km:.1f} km  ({'; '.join(h.reasons[1:])})")

    # Feedback learning demo
    store = FeedbackStore()
    for i in range(20):
        for h in hits1:
            store.log_impression(f"s{i}", h.event.id, h.features)
        store.log_outcome(f"s{i}", hits1[0].event.id, "rsvped")
        store.log_outcome(f"s{i}", hits1[-1].event.id, "dismissed")
    prior = EventWeights()
    learned = learn_event_weights(prior, store)
    print(f"\nWeight learning (20 sessions): social {prior.social:.3f} -> {learned.social:.3f}, "
          f"skill_fit {prior.skill_fit:.3f} -> {learned.skill_fit:.3f}")


if __name__ == "__main__":
    main()
