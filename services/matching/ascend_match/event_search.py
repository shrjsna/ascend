"""Cached nearby-event search + personalised ranking based on skills, past work, goals & connections."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np

from .cache import TTLCache
from .geo import GeoIndex, cell_half_diagonal_km, center, encode, haversine_km
from .ingest import Event
from .skill_graph import SkillGraph
from .social import SocialGraph
from .team import Person

RADIUS_BUCKETS = (5, 10, 25, 50, 100, 200)


@dataclass
class UserProfile:
    """User context for event discovery: current skills, target/gap skills, past work & preferences."""
    person: Person
    target_skills: dict[str, float] = field(default_factory=dict)     # skills to learn (e.g. from JD gap)
    past_work_skills: dict[str, float] = field(default_factory=dict)  # skills proven in past projects/hackathons
    kind_affinity: dict[str, float] = field(default_factory=dict)     # e.g. {"hackathon": 0.9, "workshop": 0.6}


@dataclass
class EventWeights:
    skill_fit: float = 0.28       # overlap with current & past-work skills
    growth_fit: float = 0.17      # overlap with target/gap skills (great for workshops/hackathons)
    social: float = 0.20          # friends / past teammates attending
    distance: float = 0.15        # proximity within user's radius limit
    timing: float = 0.10          # upcoming sweet spot
    kind: float = 0.05            # preferred event type from history
    popularity: float = 0.05

    def as_array(self) -> np.ndarray:
        return np.array([self.skill_fit, self.growth_fit, self.social, self.distance,
                         self.timing, self.kind, self.popularity], dtype=np.float64)

    @classmethod
    def from_array(cls, arr: np.ndarray) -> EventWeights:
        return cls(*[float(x) for x in arr])


@dataclass
class EventHit:
    event: Event
    score: float
    distance_km: float | None     # None for online events
    features: dict[str, float]    # logged for feedback / weight learning
    reasons: list[str]
    cache_status: str             # 'hit' | 'stale' | 'miss'


def _bucket_radius(r_km: float) -> int:
    for b in RADIUS_BUCKETS:
        if r_km <= b:
            return b
    return RADIUS_BUCKETS[-1]


def _cache_precision(bucket_km: int) -> int:
    # Coarse enough that nearby users share cache keys, fine enough that superset query stays tight
    if bucket_km <= 10:
        return 6   # ~1.2 km x 0.6 km
    if bucket_km <= 50:
        return 5   # ~4.9 km x 4.9 km
    return 4       # ~39 km x 19 km


class EventSearchEngine:
    """Two-level geo search: geohash-cell superset cache -> exact user-radius filter -> personalised rank."""

    def __init__(self, graph: SkillGraph, social: SocialGraph | None = None,
                 weights: EventWeights | None = None, cache: TTLCache | None = None):
        self.graph = graph
        self.social = social or SocialGraph()
        self.w = weights or EventWeights()
        self.geo = GeoIndex()
        self.events: dict[str, Event] = {}
        self.online_ids: set[str] = set()
        self.cache = cache or TTLCache(max_entries=5000, ttl_s=120, stale_s=300)
        self._event_vec: dict[str, np.ndarray] = {}

    def upsert(self, event: Event):
        self.events[event.id] = event
        self._event_vec.pop(event.id, None)
        if event.lat is not None and event.lng is not None and not event.is_online:
            self.geo.add(event.id, event.lat, event.lng)
            self.online_ids.discard(event.id)
            # Invalidate only cache entries whose coarse cell could cover this event
            ev_cells = {p: encode(event.lat, event.lng, p) for p in (4, 5, 6)}
            self.cache.invalidate(lambda k: isinstance(k, tuple) and len(k) == 3 and k[0] == "geo"
                                  and self._key_near(k, event.lat, event.lng, ev_cells))
        else:
            self.geo.remove(event.id)
            self.online_ids.add(event.id)

    @staticmethod
    def _key_near(key: tuple, lat: float, lng: float, ev_cells: dict[int, str]) -> bool:
        _, cell, bucket_km = key
        if ev_cells.get(len(cell)) == cell:
            return True
        clat, clng = center(cell)
        return haversine_km(clat, clng, lat, lng) <= bucket_km + cell_half_diagonal_km(len(cell), clat)

    def _geo_candidates(self, lat: float, lng: float, r_km: float) -> tuple[list[str], str]:
        """Fetch superset of nearby event IDs from cell cache (or GeoIndex on miss)."""
        bucket = _bucket_radius(r_km)
        prec = _cache_precision(bucket)
        cell = encode(lat, lng, prec)
        clat, clng = center(cell)
        # Expanding by the cell's half-diagonal guarantees every point inside `cell`
        # querying up to `bucket` km is covered by the cached superset.
        superset_r = bucket + cell_half_diagonal_km(prec, clat)
        key = ("geo", cell, bucket)
        ids, status = self.cache.get_or_compute(
            key, lambda: [eid for eid, _ in self.geo.query(clat, clng, superset_r)]
        )
        return ids, status

    def search(
        self,
        user: UserProfile,
        lat: float,
        lng: float,
        radius_km: float = 25.0,
        *,
        kinds: set[str] | None = None,
        include_online: bool = False,
        now: datetime | None = None,
        k: int = 20,
    ) -> list[EventHit]:
        """Find events within user's `radius_km` limit and rank them personally."""
        now = now or datetime.now(timezone.utc)
        r_km = max(1.0, min(float(radius_km), 200.0))

        cand_ids, cache_status = self._geo_candidates(lat, lng, r_km)
        # Merge current skills with proven past-work skills (past work weighted slightly higher)
        merged_skills = dict(user.person.skills)
        for s, lvl in user.past_work_skills.items():
            merged_skills[s] = max(merged_skills.get(s, 0.0), min(1.0, lvl * 1.1))
        user_cover = self.graph.soft_cover(self.graph.levels(merged_skills))
        target_levels = self.graph.levels(user.target_skills)
        user_vec = self.graph.embed_weighted(self.graph.levels(merged_skills))

        # Precompute personalised PageRank from user for 2-hop social signal
        ppr = self.social.ppr([user.person.id])
        n_soc = max(len(self.social.adj), 1)

        hits: list[EventHit] = []
        seen: set[str] = set()

        def score_event(ev: Event, dist_km: float | None):
            if ev.ends_at < now:
                return
            if kinds and ev.kind not in kinds:
                return

            # 1. Skill & past-work fit (soft graph coverage + spectral cosine blend)
            if ev.skills:
                e_idx = np.array([self.graph.idx[s] for s in ev.skills if s in self.graph.idx], dtype=int)
                e_w = np.array([w for s, w in ev.skills.items() if s in self.graph.idx], dtype=float)
            else:
                e_idx, e_w = np.array([], dtype=int), np.array([], dtype=float)

            if e_idx.size:
                soft = float((e_w * user_cover[e_idx]).sum() / e_w.sum())
                e_vec = self._get_event_vec(ev)
                cos = float(max(0.0, user_vec @ e_vec))
                skill_fit = 0.7 * soft + 0.3 * cos
                # 2. Growth fit: does this event teach/use skills in the user's gap/target list?
                if target_levels.any():
                    ev_cover = self.graph.soft_cover(self.graph.levels(ev.skills))
                    t_nz = np.nonzero(target_levels)[0]
                    growth_fit = float((target_levels[t_nz] * ev_cover[t_nz]).sum() / target_levels[t_nz].sum())
                else:
                    growth_fit = 0.0
            else:
                skill_fit, growth_fit = 0.25, 0.0

            # 3. Social proof: non-blocked connections attending
            direct_friends, ppr_sum = 0, 0.0
            trust_sum = 0.0
            for att in ev.attendee_ids:
                if att == user.person.id or self.social.is_blocked(user.person.id, att):
                    continue
                t = self.social.pair_trust(user.person.id, att)
                if t > 0:
                    trust_sum += t
                    if self.social.weight(user.person.id, att) > 0:
                        direct_friends += 1
                ppr_sum += ppr.get(att, 0.0)
            social_score = min(1.0, math.tanh(0.6 * trust_sum + 0.4 * math.log1p(n_soc * ppr_sum)))

            # 4. Distance decay within user's limit (online gets neutral 0.5)
            dist_score = 0.5 if dist_km is None else math.exp(-dist_km / max(0.6 * r_km, 1.0))

            # 5. Timing: sweet spot 1..21 days out
            days = max(0.0, (ev.starts_at - now).total_seconds() / 86400.0)
            timing = math.exp(-abs(days - 7.0) / 30.0)

            # 6. Kind affinity (learned from past attendance/clicks)
            kind_score = user.kind_affinity.get(ev.kind, 0.5)

            # 7. Popularity (gentle log-scaled)
            pop = min(1.0, ev.popularity)

            feats = {
                "skill_fit": skill_fit,
                "growth_fit": growth_fit,
                "social": social_score,
                "distance": dist_score,
                "timing": timing,
                "kind": kind_score,
                "popularity": pop,
            }
            w = self.w
            total = (
                w.skill_fit * skill_fit
                + w.growth_fit * growth_fit
                + w.social * social_score
                + w.distance * dist_score
                + w.timing * timing
                + w.kind * kind_score
                + w.popularity * pop
            )

            reasons: list[str] = []
            if dist_km is not None:
                reasons.append(f"{dist_km:.1f} km away")
            else:
                reasons.append("Online event")
            if e_idx.size:
                matched = [self.graph.slugs[i] for i in e_idx if user_cover[i] >= 0.6][:3]
                if matched:
                    reasons.append("Matches your skills: " + ", ".join(self.graph.names[s] for s in matched))
                if target_levels.any():
                    ev_cover = self.graph.soft_cover(self.graph.levels(ev.skills))
                    learned = [s for s in user.target_skills if s in self.graph.idx and ev_cover[self.graph.idx[s]] >= 0.6][:2]
                    if learned:
                        reasons.append("Helps you build: " + ", ".join(self.graph.names[s] for s in learned))
            if direct_friends:
                reasons.append(f"{direct_friends} past connection{'s' if direct_friends > 1 else ''} attending")
            elif social_score > 0.15:
                reasons.append("People in your network are attending")

            hits.append(EventHit(ev, total, dist_km, feats, reasons, cache_status))

        for eid in cand_ids:
            ev = self.events.get(eid)
            if not ev or ev.lat is None or ev.lng is None:
                continue
            d = haversine_km(lat, lng, ev.lat, ev.lng)
            if d <= r_km:
                seen.add(eid)
                score_event(ev, d)

        if include_online:
            for eid in self.online_ids:
                if eid not in seen and eid in self.events:
                    score_event(self.events[eid], None)

        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    def _get_event_vec(self, ev: Event) -> np.ndarray:
        if ev.id not in self._event_vec:
            self._event_vec[ev.id] = self.graph.embed_weighted(self.graph.levels(ev.skills))
        return self._event_vec[ev.id]
