# ascend-match

Ascend's own matching engine (reference implementation in Python). It handles:

- **Résumé ↔ JD matching** without an LLM: a skill knowledge graph gives partial credit between related skills, there's a must-have gate, and gap analysis ranks the skills to add by ROI, each with a learning path found by Dijkstra over prerequisites.
- **Team matching:** candidates are ranked by their *marginal gain* to a specific team's utility. That utility combines submodular skill coverage, Hungarian role-slot assignment, goal/availability cohesion, social-graph trust (direct ties, Adamic–Adar, personalised PageRank) and diversity. On top of that there's reciprocal (two-sided) scoring and popularity dampening.
- **Auto team formation:** rarest-skill seeding, then balanced greedy filling, then local search (swaps/moves with annealing, always keeping the best configuration found).
- **Event ingestion & deduplication** (`ingest.py`): parses `schema.org/Event` JSON-LD and RFC 5545 iCal feeds (preferred over brittle HTML scraping), tags skills automatically, and merges duplicates across sources by time window + geo distance + title similarity.
- **Cached nearby-event search & personalised ranking** (`geo.py`, `cache.py`, `event_search.py`): multi-resolution geohash index + TTL/LRU stale-while-revalidate cache keyed by `(geohash_cell, radius_bucket)`. Nearby users share cache hits while filtering to their own exact `radius_km` limit, then events are ranked by skills/past work, target/gap skills, attending connections, distance decay, timing and event-kind affinity.
- **Work markers & feedback learning** (`feedback.py`): records who worked with whom (ratings, skills demonstrated, event completion) to update the social graph and proven skills, and learns ranking weights via L2-regularised pairwise logistic regression projected onto the positive simplex.

Design doc: see `matching_algorithm.md` in the conversation artifacts.

```powershell
cd services/matching
python -m pytest -q      # 27 tests
python demo.py           # JD match + suggestions + auto-formation + nearby events + weight learning
```

## Baseline (Python, for the Rust port to beat)

| Operation | Size | Python |
|---|---|---|
| Kernel build | 51 skills | 1.9 ms |
| `suggest()` | 298 candidates | 98 ms |
| `auto_form()` | 120 people → 30 teams | 2.6 s (500 ms of local search) |

Planned optimisations: incremental team evaluation (cache each team's product of $(1 - \text{cover})$, so a candidate's delta costs $O(q)$ instead of a full re-evaluation), then the Rust port (`crates/ascend_core`, PyO3 + rayon + `pathfinding` Kuhn–Munkres), with parity tests against this package.
