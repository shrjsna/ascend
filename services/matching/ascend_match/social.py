"""Social graph: time-decayed weighted ties, Adamic-Adar, personalised PageRank."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from scipy.sparse import csr_matrix

SIGNAL_WEIGHTS = {
    "teammate_rated_high": 1.0,
    "teammate": 0.6,
    "dm_accepted": 0.3,
    "co_attended": 0.2,
    "same_college": 0.1,
    "teammate_rated_low": -0.5,
}
DECAY_DAYS = 180.0
AA_GAMMA = 0.3


class SocialGraph:
    def __init__(self):
        self.adj: dict[str, dict[str, float]] = defaultdict(dict)
        self.blocked: set[frozenset] = set()
        self._mat = None

    # ---------------------------------------------------------------- mutation
    def add(self, u: str, v: str, signal: str, age_days: float = 0.0):
        if u == v or self.is_blocked(u, v):
            return
        w = SIGNAL_WEIGHTS[signal] * math.exp(-age_days / DECAY_DAYS)
        self.adj[u][v] = self.adj[u].get(v, 0.0) + w
        self.adj[v][u] = self.adj[v].get(u, 0.0) + w
        self._mat = None

    def block(self, u: str, v: str):
        self.blocked.add(frozenset((u, v)))
        self.adj[u].pop(v, None)
        self.adj[v].pop(u, None)
        self._mat = None

    def is_blocked(self, u: str, v: str) -> bool:
        return frozenset((u, v)) in self.blocked

    # ---------------------------------------------------------------- signals
    def weight(self, u: str, v: str) -> float:
        return self.adj.get(u, {}).get(v, 0.0)

    def _pos_neighbors(self, u: str) -> set[str]:
        return {v for v, w in self.adj.get(u, {}).items() if w > 0}

    def adamic_adar(self, u: str, v: str) -> tuple[float, int]:
        common = self._pos_neighbors(u) & self._pos_neighbors(v)
        score = sum(1.0 / math.log(1 + max(2, len(self._pos_neighbors(z)))) for z in common)
        return score, len(common)

    def pair_trust(self, u: str, v: str) -> float:
        """In [-1, 1]: direct tie plus friends-of-friends evidence."""
        aa, _ = self.adamic_adar(u, v)
        return math.tanh(self.weight(u, v) + AA_GAMMA * aa)

    def ppr(self, seeds: list[str], restart: float = 0.25, iters: int = 30) -> dict[str, float]:
        """Personalised PageRank from `seeds` over positive edges (power iteration)."""
        if self._mat is None:
            nodes = sorted(self.adj)
            index = {n: i for i, n in enumerate(nodes)}
            r, c, d = [], [], []
            for u, nbrs in self.adj.items():
                pos = {v: w for v, w in nbrs.items() if w > 0}
                tot = sum(pos.values())
                for v, w in pos.items():
                    r.append(index[v]); c.append(index[u]); d.append(w / tot)   # column-stochastic
            self._mat = (nodes, index, csr_matrix((d, (r, c)), shape=(len(nodes), len(nodes))))
        nodes, index, M = self._mat
        s = np.zeros(len(nodes))
        for x in seeds:
            if x in index:
                s[index[x]] = 1.0
        if s.sum() == 0:
            return {}
        s /= s.sum()
        p = s.copy()
        for _ in range(iters):
            p = (1 - restart) * (M @ p) + restart * s
        return {n: float(p[i]) for i, n in enumerate(nodes) if p[i] > 0}

    def network_proximity(self, candidate: str, members: list[str]) -> float:
        """0..1 proximity of candidate to the team's network neighbourhood (PPR, log-scaled)."""
        if not members:
            return 0.0
        p = self.ppr(members)
        n = max(len(self.adj), 1)
        return float(min(1.0, math.log1p(n * p.get(candidate, 0.0)) / math.log1p(n)))
