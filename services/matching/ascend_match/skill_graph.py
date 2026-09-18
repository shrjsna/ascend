"""Skill knowledge graph: similarity kernel, graph embeddings, learning paths."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from . import taxonomy

IMPLIES_W = 0.8      # knowing `react` implies a good chunk of its prerequisite `javascript`
ENABLES_W = 0.35     # knowing `javascript` gives partial credit toward `react`
CATEGORY_W = 0.2     # same category, no explicit edge
HOP_DECAY = 0.9      # each extra hop multiplies similarity by this


@dataclass(frozen=True)
class LearningStep:
    skill: str
    known: bool


class SkillGraph:
    """Directed weighted skill graph.

    K[a, b] = how much knowing skill `a` (at level 1.0) covers skill `b`, computed as the
    maximum-product path a -> b (Dijkstra on -log w), with a decay per extra hop. It is
    asymmetric on purpose: Next.js implies React strongly, React implies Next.js less.
    """

    def __init__(self, skills=None, related=None, prerequisites=None):
        skills = skills if skills is not None else taxonomy.SKILLS
        related = related if related is not None else taxonomy.RELATED
        prerequisites = prerequisites if prerequisites is not None else taxonomy.PREREQUISITES

        self.slugs: list[str] = [s[0] for s in skills]
        self.names: dict[str, str] = {s[0]: s[1] for s in skills}
        self.idx: dict[str, int] = {s: i for i, s in enumerate(self.slugs)}
        self.category = np.array([s[2] for s in skills])
        self.difficulty = np.array([s[3] for s in skills], dtype=np.float64)
        self.aliases: dict[str, str] = {}
        for slug, name, _cat, _d, al in skills:
            for a in [slug.replace("_", " "), name, *al]:
                self.aliases[a.lower()] = slug

        n = self.n = len(self.slugs)
        W = np.zeros((n, n), dtype=np.float64)
        same_cat = self.category[:, None] == self.category[None, :]
        W[same_cat] = CATEGORY_W
        for a, b, w in related:
            i, j = self.idx[a], self.idx[b]
            W[i, j] = max(W[i, j], w)
            W[j, i] = max(W[j, i], w)
        self._prereq: list[tuple[int, int, float]] = []
        for p, s, cost in prerequisites:
            i, j = self.idx[p], self.idx[s]
            W[j, i] = max(W[j, i], IMPLIES_W)
            W[i, j] = max(W[i, j], ENABLES_W)
            self._prereq.append((i, j, cost))
        np.fill_diagonal(W, 0.0)
        self.W = W
        self.K = self._max_product_kernel(W)
        self._embedding_cache: dict[int, np.ndarray] = {}

    # ------------------------------------------------------------------ kernel
    @staticmethod
    def _max_product_kernel(W: np.ndarray) -> np.ndarray:
        rows, cols = np.nonzero(W)
        cost = -np.log(W[rows, cols]) - math.log(HOP_DECAY)
        G = csr_matrix((cost, (rows, cols)), shape=W.shape)
        D = dijkstra(G, directed=True)
        K = np.exp(-D) / HOP_DECAY             # first hop carries no decay
        np.fill_diagonal(K, 1.0)
        return np.clip(np.nan_to_num(K, nan=0.0, posinf=0.0), 0.0, 1.0)

    def sim(self, a: str, b: str) -> float:
        return float(self.K[self.idx[a], self.idx[b]])

    # ------------------------------------------------------------------ vectors
    def levels(self, skills: dict[str, float]) -> np.ndarray:
        v = np.zeros(self.n)
        for s, lvl in skills.items():
            if s in self.idx:
                v[self.idx[s]] = max(v[self.idx[s]], float(np.clip(lvl, 0.0, 1.0)))
        return v

    def soft_cover(self, levels: np.ndarray) -> np.ndarray:
        """cover[j] = max_s level[s] * K[s, j]  (graph-aware coverage of every skill)."""
        nz = np.nonzero(levels)[0]
        if nz.size == 0:
            return np.zeros(self.n)
        return (levels[nz, None] * self.K[nz]).max(axis=0)

    def embeddings(self, dim: int = 32) -> np.ndarray:
        """Spectral skill embeddings: truncated SVD of the symmetrised kernel (rows L2-normalised)."""
        if dim not in self._embedding_cache:
            S = (self.K + self.K.T) / 2.0
            U, sigma, _ = np.linalg.svd(S)
            d = min(dim, self.n)
            E = U[:, :d] * np.sqrt(sigma[:d])
            E /= np.linalg.norm(E, axis=1, keepdims=True) + 1e-12
            self._embedding_cache[dim] = E
        return self._embedding_cache[dim]

    def embed_weighted(self, weights: np.ndarray, dim: int = 32) -> np.ndarray:
        v = weights @ self.embeddings(dim)
        return v / (np.linalg.norm(v) + 1e-12)

    # ------------------------------------------------------------------ learning paths
    def learning_costs(self, levels: np.ndarray):
        """Dijkstra from a virtual 'what I know' node over the prerequisite DAG.

        Returns (cost[n], predecessor[n]) where cost[j] is the effort to learn skill j.
        """
        n = self.n
        src = n
        rows, cols, data = [], [], []
        for j in range(n):                       # learning from scratch / topping up a known skill
            rows.append(src); cols.append(j)
            data.append(max(1e-6, (1.0 - levels[j]) * self.difficulty[j]))
        for i, j, c in self._prereq:             # learn j once i is known
            rows.append(i); cols.append(j); data.append(c)
        G = csr_matrix((data, (rows, cols)), shape=(n + 1, n + 1))
        dist, pred = dijkstra(G, directed=True, indices=src, return_predecessors=True)
        return dist[:n], pred[:n]

    def learning_path(self, pred: np.ndarray, target: int, levels: np.ndarray) -> list[LearningStep]:
        path, cur = [], target
        while cur >= 0 and cur < self.n:
            path.append(cur)
            cur = pred[cur]
        path.reverse()
        return [LearningStep(self.slugs[i], bool(levels[i] >= 0.6)) for i in path]
