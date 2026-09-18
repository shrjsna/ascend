"""Team utility F(T), marginal gain, reciprocal scoring and explanations."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
from scipy.optimize import linear_sum_assignment

from .skill_graph import SkillGraph
from .social import SocialGraph

GOAL_KEYS = ("win", "learn", "ship", "network", "portfolio")
MUST_EPS = 0.15


@dataclass
class Person:
    id: str
    skills: dict[str, float]
    goals: dict[str, float] = field(default_factory=lambda: {"learn": 1.0})
    commitment_hours: float = 10.0
    availability: frozenset[int] | None = None     # hour-of-week slots 0..167
    level: int = 1                                  # 0 beginner .. 4 expert
    college: str | None = None
    preferred_roles: tuple[str, ...] = ()
    preferred_size: tuple[int, int] | None = None
    mode: str = "any"                               # offline | online | any
    pending_requests: int = 0


@dataclass
class Role:
    name: str
    skills: dict[str, float]
    count: int = 1
    must: tuple[str, ...] = ()


@dataclass
class TeamSpec:
    id: str
    capacity: int
    roles: list[Role]
    goals: dict[str, float] = field(default_factory=lambda: {"win": 0.5, "learn": 0.5})
    commitment_hours: float = 10.0
    mode: str = "any"
    min_overlap_hours: int = 0


@dataclass
class Weights:
    cov: float = 0.35
    role: float = 0.25
    goal: float = 0.15
    social: float = 0.15
    div: float = 0.10
    network: float = 0.05        # PPR proximity boost at suggestion time
    popularity_mu: float = 0.15  # exposure dampening
    calib_k: float = 12.0        # logistic calibration of marginal gain
    calib_m: float = 0.04


@dataclass
class Breakdown:
    total: float
    cov: float
    role: float
    goal: float
    social: float
    div: float
    pen: float
    assignment: dict[str, str]         # person id -> role slot name


@dataclass
class Suggestion:
    person_id: str
    score: float
    delta: float
    team_fit: float          # calibrated delta (team wants candidate)
    candidate_fit: float     # P(candidate wants team)
    network: float
    role: str | None
    reasons: list[str]


def _goal_vec(g: dict[str, float]) -> np.ndarray:
    v = np.array([max(0.0, g.get(k, 0.0)) for k in GOAL_KEYS])
    n = np.linalg.norm(v)
    return v / n if n else np.full(len(GOAL_KEYS), 1 / math.sqrt(len(GOAL_KEYS)))


def _modes_ok(a: str, b: str) -> bool:
    return a == "any" or b == "any" or a == b


class _SpecCache:
    """Per-team-spec precomputation: requirement vector and role-slot matrix over required skills."""

    def __init__(self, spec: TeamSpec, graph: SkillGraph):
        req: dict[str, float] = {}
        for role in spec.roles:
            for s, w in role.skills.items():
                req[s] = req.get(s, 0.0) + w * role.count
        self.skills = list(req)
        self.idx = np.array([graph.idx[s] for s in self.skills], dtype=int)
        self.r = np.array([req[s] for s in self.skills])
        local = {s: i for i, s in enumerate(self.skills)}
        slots, names, musts = [], [], []
        for role in spec.roles:
            row = np.zeros(len(self.skills))
            for s, w in role.skills.items():
                row[local[s]] = w
            row /= row.sum()
            for _ in range(role.count):
                slots.append(row)
                names.append(role.name)
                musts.append(np.array([local[m] for m in role.must], dtype=int))
        self.slot_w = np.array(slots)               # (slots, q)
        self.slot_names = names
        self.slot_must = musts
        self.must_idx = np.unique(np.concatenate(musts)) if musts else np.array([], dtype=int)
        self.goal = _goal_vec(spec.goals)


class TeamScorer:
    def __init__(self, graph: SkillGraph, social: SocialGraph | None = None, weights: Weights | None = None):
        self.graph = graph
        self.social = social or SocialGraph()
        self.w = weights or Weights()
        self._cover: dict[tuple, np.ndarray] = {}
        self._specs: dict[str, _SpecCache] = {}
        self._trust: dict[frozenset, float] = {}

    # ------------------------------------------------------------ caches
    def cover(self, p: Person) -> np.ndarray:
        key = (p.id, tuple(sorted(p.skills.items())))      # skill edits invalidate automatically
        if key not in self._cover:
            self._cover[key] = self.graph.soft_cover(self.graph.levels(p.skills))
        return self._cover[key]

    def spec(self, spec: TeamSpec) -> _SpecCache:
        if spec.id not in self._specs:
            self._specs[spec.id] = _SpecCache(spec, self.graph)
        return self._specs[spec.id]

    def trust(self, a: str, b: str) -> float:
        key = frozenset((a, b))
        if key not in self._trust:
            self._trust[key] = self.social.pair_trust(a, b)
        return self._trust[key]

    def invalidate(self):
        self._cover.clear(); self._trust.clear(); self._specs.clear()

    # ------------------------------------------------------------ utility F(T)
    def evaluate(self, spec: TeamSpec, members: list[Person]) -> Breakdown:
        if not members:
            return Breakdown(0, 0, 0, 0, 0, 0, 0, {})
        if len(members) > spec.capacity:
            return Breakdown(-math.inf, 0, 0, 0, 0, 0, math.inf, {})
        sc = self.spec(spec)
        C = np.stack([self.cover(p)[sc.idx] for p in members])            # (m, q)

        # 1. coverage: probabilistic OR per required skill  (monotone submodular)
        cov_t = 1.0 - np.prod(1.0 - C, axis=0)
        cov = float(sc.r @ cov_t / sc.r.sum())

        # 2. role fit: Hungarian assignment of members to role slots
        fit = C @ sc.slot_w.T                                               # (m, slots)
        for k, must in enumerate(sc.slot_must):
            if must.size:
                fit[:, k] *= np.prod(MUST_EPS + (1 - MUST_EPS) * C[:, must], axis=1) ** (1 / must.size)
        rows, cols = linear_sum_assignment(fit, maximize=True)
        role = float(fit[rows, cols].sum() / len(sc.slot_names))
        assignment = {members[r].id: sc.slot_names[c] for r, c in zip(rows, cols)}

        # 3. goal cohesion x availability overlap x commitment fit
        G = np.stack([_goal_vec(p.goals) for p in members])
        to_spec = float((G @ sc.goal).mean())
        pairwise = float(np.mean([G[i] @ G[j] for i, j in combinations(range(len(members)), 2)])) if len(members) > 1 else 1.0
        goal_cos = 0.5 * to_spec + 0.5 * pairwise
        avail = [p.availability for p in members if p.availability is not None]
        if avail and spec.min_overlap_hours > 0:
            overlap = len(frozenset.intersection(*avail))
            avail_f = min(1.0, overlap / spec.min_overlap_hours)
        else:
            avail_f = 1.0
        commit = float(np.mean([1 - abs(p.commitment_hours - spec.commitment_hours) /
                                max(p.commitment_hours, spec.commitment_hours, 1) for p in members]))
        goal = goal_cos * (0.5 + 0.5 * avail_f) * (0.7 + 0.3 * commit)

        # 4. social trust (mean pairwise)
        social = float(np.mean([self.trust(a.id, b.id) for a, b in combinations(members, 2)])) if len(members) > 1 else 0.0

        # 5. diversity: college entropy + experience spread (mentor bonus)
        div = 0.0
        if len(members) > 1:
            cols_ = [p.college or f"_{p.id}" for p in members]
            _, counts = np.unique(cols_, return_counts=True)
            prob = counts / counts.sum()
            ent = float(-(prob * np.log(prob)).sum() / math.log(len(members)))
            lv = np.array([p.level for p in members], dtype=float)
            spread = min(1.0, lv.std() / 1.5)
            mentor = 0.2 if lv.max() >= 3 and lv.min() <= 1 else 0.0
            div = min(1.0, 0.5 * ent + 0.5 * spread + mentor)

        # 6. penalties: unmet must-haves grow as the team fills; mode conflicts
        fill = len(members) / spec.capacity
        pen = 0.0
        if sc.must_idx.size:
            pen += 0.3 * fill * float((1 - cov_t[sc.must_idx]).mean())
        pen += 0.5 * sum(not _modes_ok(p.mode, spec.mode) for p in members)

        w = self.w
        total = w.cov * cov + w.role * role + w.goal * goal + w.social * social + w.div * div - pen
        return Breakdown(total, cov, role, goal, social, div, pen, assignment)

    def delta(self, spec: TeamSpec, members: list[Person], cand: Person) -> float:
        return self.evaluate(spec, members + [cand]).total - self.evaluate(spec, members).total

    # ------------------------------------------------------------ two-sided
    def candidate_fit(self, spec: TeamSpec, cand: Person, assigned_role: str | None) -> float:
        if cand.preferred_roles:
            role_m = 1.0 if assigned_role in cand.preferred_roles else 0.3
        else:
            role_m = 0.7
        goal_cos = float(_goal_vec(cand.goals) @ self.spec(spec).goal)
        size = 1.0
        if cand.preferred_size and not (cand.preferred_size[0] <= spec.capacity <= cand.preferred_size[1]):
            size = 0.5
        return role_m * (0.3 + 0.7 * goal_cos) * size

    def eligible(self, spec: TeamSpec, members: list[Person], cand: Person) -> bool:
        ids = {m.id for m in members}
        return (cand.id not in ids and len(members) < spec.capacity and _modes_ok(cand.mode, spec.mode)
                and not any(self.social.is_blocked(cand.id, m.id) for m in members))

    def suggest(self, spec: TeamSpec, members: list[Person], pool: list[Person], k: int = 10) -> list[Suggestion]:
        base = self.evaluate(spec, members)
        sc = self.spec(spec)
        member_ids = [m.id for m in members]
        ppr = self.social.ppr(member_ids) if member_ids else {}
        n_soc = max(len(self.social.adj), 1)
        out: list[Suggestion] = []
        for c in pool:
            if not self.eligible(spec, members, c):
                continue
            after = self.evaluate(spec, members + [c])
            d = after.total - base.total
            team_fit = 1.0 / (1.0 + math.exp(-self.w.calib_k * (d - self.w.calib_m)))
            role = after.assignment.get(c.id)
            cand_fit = self.candidate_fit(spec, c, role)
            harmonic = 2 * team_fit * cand_fit / (team_fit + cand_fit + 1e-12)
            net = min(1.0, math.log1p(n_soc * ppr.get(c.id, 0.0)) / math.log1p(n_soc)) if ppr else 0.0
            score = (harmonic + self.w.network * net) / (1 + self.w.popularity_mu * math.log1p(c.pending_requests))
            out.append(Suggestion(c.id, score, d, team_fit, cand_fit, net, role,
                                  self._reasons(spec, sc, members, c, role, after)))
        out.sort(key=lambda s: -s.score)
        return out[:k]

    # ------------------------------------------------------------ explanations
    def _reasons(self, spec, sc, members, c, role, after) -> list[str]:
        reasons = []
        cc = self.cover(c)[sc.idx]
        team_cov = (1 - np.prod([1 - self.cover(m)[sc.idx] for m in members], axis=0)) if members else np.zeros(len(sc.idx))
        new = [sc.skills[i] for i in np.argsort(-sc.r * cc * (1 - team_cov)) if cc[i] >= 0.6 and team_cov[i] < 0.5][:3]
        if new:
            reasons.append("Covers missing " + ", ".join(self.graph.names[s] for s in new))
        if role:
            reasons.append(f"Fits the {role} role")
        mutual = max((self.social.adamic_adar(c.id, m.id)[1] for m in members), default=0)
        direct = [m.id for m in members if self.social.weight(c.id, m.id) > 0]
        if direct:
            reasons.append("Has worked with your team before")
        elif mutual:
            reasons.append(f"{mutual} mutual connection{'s' if mutual > 1 else ''}")
        if c.availability is not None and members and all(m.availability is not None for m in members):
            ov = len(frozenset.intersection(c.availability, *[m.availability for m in members]))
            reasons.append(f"Overlaps {ov} h/week with your team")
        return reasons
