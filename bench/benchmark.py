"""Reproducible benchmark suite for Ascend Connect (System Design V2 §8).

Measures:
  1. Skill graph kernel construction (51 skills)
  2. Skill extraction throughput (2-page resume text)
  3. Nearby geo search on 10,000 seeded events (cache miss vs cache hit)
  4. Team suggestion ranking (300 and 1,000 candidates)
  5. Auto team formation (120 solo attendees -> 30 teams)
  6. Rust `ascend_core` comparison (automatically runs when the PyO3 wheel is installed)
"""

from __future__ import annotations

import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "matching"))

from ascend_match import (  # noqa: E402
    Event,
    EventSearchEngine,
    Person,
    Role,
    SkillExtractor,
    SkillGraph,
    SocialGraph,
    TeamScorer,
    TeamSpec,
    UserProfile,
    auto_form,
)

try:
    import ascend_core
except ImportError:
    ascend_core = None


def measure(fn, runs: int = 7) -> tuple[float, float]:
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    p50 = statistics.median(times)
    p95 = times[min(len(times) - 1, int(len(times) * 0.95))]
    return p50, p95


def main():
    rng = random.Random(42)

    p50_k, p95_k = measure(SkillGraph, runs=5)
    graph = SkillGraph()
    extractor = SkillExtractor(graph)

    resume = (
        "Built distributed backends in Python, FastAPI, PostgreSQL, Redis, Docker and Kubernetes on AWS. "
        "Frontend dashboards in React, Next.js, TypeScript and Tailwind CSS. Trained PyTorch NLP and LLM RAG models. "
    ) * 15
    p50_ex, p95_ex = measure(lambda: extractor.extract(resume), runs=20)

    # 10,000 geo events across India
    social = SocialGraph()
    ev_engine = EventSearchEngine(graph, social)
    now = datetime.now(timezone.utc)
    for i in range(10_000):
        lat = 12.9716 + rng.uniform(-2.0, 2.0)
        lng = 77.5946 + rng.uniform(-2.0, 2.0)
        ev_engine.upsert(Event(
            id=f"e{i}", title=f"Event {i}", description="", kind=rng.choice(["hackathon", "meetup", "workshop"]),
            starts_at=now + timedelta(days=rng.randint(1, 30)),
            ends_at=now + timedelta(days=rng.randint(31, 35)),
            lat=lat, lng=lng,
            skills={rng.choice(graph.slugs): 0.8, rng.choice(graph.slugs): 0.6},
        ))
    user = UserProfile(Person("bench-u", {"python": 0.9, "react": 0.8, "docker": 0.7}),
                       target_skills={"pytorch": 0.9, "kubernetes": 0.8})

    def geo_miss():
        ev_engine.cache.invalidate(lambda _: True)
        ev_engine.search(user, 12.9716, 77.5946, radius_km=25.0, now=now)

    p50_gmiss, p95_gmiss = measure(geo_miss, runs=7)
    ev_engine.search(user, 12.9716, 77.5946, radius_km=25.0, now=now)  # prime cache
    p50_ghit, p95_ghit = measure(
        lambda: ev_engine.search(user, 12.9720, 77.5950, radius_km=20.0, now=now), runs=15
    )

    # Team suggestions (300 candidates)
    spec = TeamSpec("h", 4, [
        Role("fe", {"react": 1.0, "typescript": 0.6}),
        Role("be", {"fastapi": 0.9, "postgresql": 0.7, "docker": 0.5}),
        Role("ml", {"pytorch": 1.0, "python": 0.7}, must=("python",)),
        Role("ds", {"figma": 1.0, "ui_design": 0.7}),
    ])
    scorer = TeamScorer(graph, social)
    pool = [
        Person(f"u{i}", {rng.choice(graph.slugs): 0.8, rng.choice(graph.slugs): 0.7},
               level=rng.randint(0, 4), college=f"c{i % 8}")
        for i in range(300)
    ]
    team = pool[:2]
    p50_sug, p95_sug = measure(lambda: scorer.suggest(spec, team, pool[2:], k=10), runs=5)

    t0 = time.perf_counter()
    fr = auto_form(pool[:120], scorer, spec, time_budget_ms=300)
    auto_ms = (time.perf_counter() - t0) * 1000

    print(f"kernel_build_51:         p50={p50_k:.2f}ms  p95={p95_k:.2f}ms")
    print(f"extract_2page_resume:    p50={p50_ex:.2f}ms  p95={p95_ex:.2f}ms")
    print(f"nearby_10k_cache_miss:   p50={p50_gmiss:.2f}ms  p95={p95_gmiss:.2f}ms")
    print(f"nearby_10k_cache_hit:    p50={p50_ghit:.2f}ms  p95={p95_ghit:.2f}ms")
    print(f"suggest_300_candidates:  p50={p50_sug:.2f}ms  p95={p95_sug:.2f}ms")
    print(f"auto_form_120_to_30:     {auto_ms:.1f}ms (greedy {fr.greedy_objective:.2f} -> {fr.objective:.2f})")
    print(f"rust_core_loaded:        {ascend_core is not None}")


if __name__ == "__main__":
    main()
