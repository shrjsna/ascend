"""User work markers ("who worked with whom") + feedback loop + pairwise weight learning.

Closes the loop across the whole platform:
  1. WorkMarker records completed hackathons/teams, peer ratings, and skills demonstrated ->
     updates SocialGraph edges, boosts proven past_work_skills, and updates event-kind affinity.
  2. FeedbackStore logs impressions (with their feature vectors) and user actions ->
     generates pairwise preferences within each query session.
  3. learn_weights() runs L2-regularised pairwise logistic regression projected onto the
     positive simplex (w >= min_w, sum(w) = 1), so weights stay interpretable and never blow up.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np

from .event_search import EventWeights, UserProfile
from .social import SocialGraph
from .team import Weights

# Graded relevance strength for outcomes (higher = stronger positive signal)
OUTCOME_STRENGTH: dict[str, float] = {
    "dismissed": -1.0,
    "declined": -0.5,
    "shown": 0.0,
    "clicked": 1.0,
    "bookmarked": 1.5,
    "requested": 2.0,
    "rsvped": 2.5,
    "accepted": 3.0,
    "attended": 3.5,
    "completed": 4.0,
    "rated_high": 5.0,
}

EVENT_FEATURE_KEYS = ("skill_fit", "growth_fit", "social", "distance", "timing", "kind", "popularity")
TEAM_FEATURE_KEYS = ("cov", "role", "goal", "social", "div")


@dataclass
class WorkMarker:
    """Record of people who actually worked together on an event / team."""
    event_id: str
    event_kind: str                                  # hackathon | meetup | workshop
    team_id: str
    members: list[str]
    skills_used: dict[str, list[str]] = field(default_factory=dict)   # user_id -> [skill_slugs]
    ratings: dict[tuple[str, str], int] = field(default_factory=dict) # (rater, ratee) -> 1..5
    completed: bool = True
    age_days: float = 0.0


def apply_work_marker(
    marker: WorkMarker,
    social: SocialGraph,
    profiles: dict[str, UserProfile] | None = None,
):
    """Feed a real-world collaboration marker back into the social graph and user profiles."""
    # 1. Social graph edges between every pair of teammates
    for u, v in combinations(marker.members, 2):
        r_uv = marker.ratings.get((u, v))
        r_vu = marker.ratings.get((v, u))
        pair_ratings = [r for r in (r_uv, r_vu) if r is not None]
        if pair_ratings:
            avg = sum(pair_ratings) / len(pair_ratings)
            if avg >= 4.0:
                sig = "teammate_rated_high"
            elif avg <= 2.0:
                sig = "teammate_rated_low"
            else:
                sig = "teammate"
        else:
            sig = "teammate"
        social.add(u, v, sig, age_days=marker.age_days)

    if not profiles:
        return

    # 2. Proven skills & event-kind affinity
    boost = 0.85 if marker.completed else 0.65
    for uid in marker.members:
        prof = profiles.get(uid)
        if not prof:
            continue
        for slug in marker.skills_used.get(uid, ()):
            prev = prof.past_work_skills.get(slug, 0.0)
            prof.past_work_skills[slug] = max(prev, boost)
            # Completing work in a skill also removes/lowers it from target gaps if mastered
            if marker.completed and slug in prof.target_skills:
                prof.target_skills[slug] = max(0.0, prof.target_skills[slug] - 0.5)
        # Update kind affinity via exponential moving average
        cur = prof.kind_affinity.get(marker.event_kind, 0.5)
        target = 0.95 if marker.completed else 0.7
        prof.kind_affinity[marker.event_kind] = 0.7 * cur + 0.3 * target


@dataclass
class Impression:
    session_id: str
    item_id: str
    features: dict[str, float]
    strength: float = 0.0


class FeedbackStore:
    """Stores shown items + outcomes and emits training pairs for pairwise weight learning."""

    def __init__(self):
        self._sessions: dict[str, dict[str, Impression]] = defaultdict(dict)

    def log_impression(self, session_id: str, item_id: str, features: dict[str, float]):
        self._sessions[session_id][item_id] = Impression(session_id, item_id, dict(features), 0.0)

    def log_outcome(self, session_id: str, item_id: str, outcome: str):
        imp = self._sessions.get(session_id, {}).get(item_id)
        if imp is None:
            return
        val = OUTCOME_STRENGTH[outcome]
        # Keep the strongest signal (or explicit negative if dismissed/declined)
        if val < 0:
            imp.strength = min(imp.strength, val)
        else:
            imp.strength = max(imp.strength, val)

    def training_pairs(self, feature_keys: tuple[str, ...]) -> list[tuple[np.ndarray, np.ndarray, float]]:
        """Return [(x_pos, x_neg, pair_weight)] for all items with distinct outcomes in the same session."""
        pairs: list[tuple[np.ndarray, np.ndarray, float]] = []
        for items in self._sessions.values():
            arr = list(items.values())
            for i in range(len(arr)):
                for j in range(i + 1, len(arr)):
                    a, b = arr[i], arr[j]
                    diff = a.strength - b.strength
                    if abs(diff) < 0.5:
                        continue
                    pos, neg = (a, b) if diff > 0 else (b, a)
                    x_pos = np.array([pos.features.get(k, 0.0) for k in feature_keys], dtype=np.float64)
                    x_neg = np.array([neg.features.get(k, 0.0) for k in feature_keys], dtype=np.float64)
                    pairs.append((x_pos, x_neg, min(3.0, abs(diff))))
        return pairs


def _project_simplex(v: np.ndarray, min_w: float = 0.02) -> np.ndarray:
    """Project `v` onto {w : w_i >= min_w, sum(w) = 1}."""
    n = len(v)
    rem = 1.0 - n * min_w
    z = np.maximum(v - min_w, 0.0)
    if z.sum() <= 1e-12:
        return np.full(n, 1.0 / n)
    # Duchi et al. Euclidean projection onto simplex of radius `rem`
    u = np.sort(v - min_w)[::-1]
    cssv = np.cumsum(u) - rem
    ind = np.arange(1, n + 1)
    cond = u - cssv / ind > 0
    rho = ind[cond][-1]
    theta = cssv[cond][-1] / rho
    return np.maximum(v - min_w - theta, 0.0) + min_w


def learn_weights(
    prior: np.ndarray,
    pairs: list[tuple[np.ndarray, np.ndarray, float]],
    *,
    lr: float = 0.25,
    l2: float = 0.08,
    steps: int = 200,
    min_w: float = 0.02,
) -> np.ndarray:
    """Pairwise logistic regression regularised toward `prior`, projected onto the positive simplex."""
    w0 = _project_simplex(np.asarray(prior, dtype=np.float64), min_w=min_w)
    if not pairs:
        return w0
    D = np.stack([xp - xn for xp, xn, _ in pairs])             # (m, d)
    pw = np.array([wt for _, _, wt in pairs], dtype=np.float64)
    pw /= pw.sum()

    w = w0.copy()
    # Scale regularisation up when sample size is small so a handful of clicks only nudge weights
    eff_l2 = l2 * max(1.0, 50.0 / len(pairs))
    for _ in range(steps):
        margins = np.clip(D @ w, -30.0, 30.0)
        # sigmoid(-margin) = 1 / (1 + exp(margin))
        sig = 1.0 / (1.0 + np.exp(margins))
        grad = -(pw * sig) @ D + eff_l2 * (w - w0)
        w = _project_simplex(w - lr * grad, min_w=min_w)
    return w


def learn_event_weights(prior: EventWeights, store: FeedbackStore, **kw) -> EventWeights:
    pairs = store.training_pairs(EVENT_FEATURE_KEYS)
    return EventWeights.from_array(learn_weights(prior.as_array(), pairs, **kw))


def learn_team_weights(prior: Weights, store: FeedbackStore, **kw) -> Weights:
    pairs = store.training_pairs(TEAM_FEATURE_KEYS)
    base = np.array([prior.cov, prior.role, prior.goal, prior.social, prior.div], dtype=np.float64)
    w = learn_weights(base, pairs, **kw)
    return Weights(cov=float(w[0]), role=float(w[1]), goal=float(w[2]), social=float(w[3]), div=float(w[4]),
                   network=prior.network, popularity_mu=prior.popularity_mu,
                   calib_k=prior.calib_k, calib_m=prior.calib_m)
