# Ascend Connect Benchmark Results (System Design V2 §8)

Measured locally via `python bench/benchmark.py` (Python 3.14, numpy 2.4, scipy 1.17).

| Operation | Scale | Python Baseline (p50 / p95) | V2 Budget | Notes |
|---|---|---|---|---|
| Skill graph kernel build | 51 skills | **1.12 ms / 2.48 ms** | < 10 ms | One-time startup cost |
| Skill extraction (2-page résumé) | ~3 KB text | **0.72 ms / 1.47 ms** | < 1 ms | Rust `ascend_core::SkillMatcher` (Aho–Corasick) targets < 0.2 ms |
| Nearby geo search (cache miss) | 10,000 events, 25 km | **10.52 ms / 21.58 ms** | < 60 ms | Multi-level geohash covering + exact haversine + personalised rank |
| Nearby geo search (cache hit) | 10,000 events, 20 km | **9.37 ms / 16.36 ms** | < 15 ms (p50) | Shared coarse-cell cache + exact user radius filter |
| Team suggestions (`suggest`) | 300 candidates | **100.41 ms / 128.58 ms** | < 30 ms (5k) | Primary hot path targeted by `crates/ascend_core` (bitset + rayon) |
| Auto team formation | 120 attendees → 30 teams | **2,791 ms** | < 300 ms | Includes 300 ms local search budget |

## Re-running with Rust `ascend_core` (Docker / maturin)
```powershell
docker compose -f infra/docker-compose.yml up --build
# Inside the api container (where maturin built the Rust wheel):
docker compose -f infra/docker-compose.yml exec api python /app/bench/benchmark.py
```

## Load Testing (k6)
```powershell
k6 run bench/k6_load.js
```
