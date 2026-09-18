"""Auto team formation: rarest-skill seeding, balanced greedy fill, local search (swaps + moves)."""

from __future__ import annotations

import dataclasses
import math
import random
import time
from dataclasses import dataclass

import numpy as np

from .team import Person, TeamScorer, TeamSpec


@dataclass
class FormedTeam:
    spec: TeamSpec
    members: list[Person]
    utility: float


@dataclass
class FormationResult:
    teams: list[FormedTeam]
    unassigned: list[Person]
    objective: float
    greedy_objective: float
    swaps: int


def _rarity_seeds(people: list[Person], scorer: TeamScorer, template: TeamSpec, k: int) -> list[Person]:
    sc = scorer.spec(template)
    C = np.stack([scorer.cover(p)[sc.idx] for p in people])          # (n, q)
    supply = (C >= 0.6).sum(axis=0) + 1                                # how many people cover each skill
    rarity = (C * (sc.r / supply)).max(axis=1)                         # scarcest valued skill each person brings
    seeds, used_skills = [], set()
    for i in np.argsort(-rarity):
        top = int(np.argmax(C[i] * sc.r / supply))
        if top in used_skills and len(used_skills) < len(sc.skills):
            continue
        seeds.append(people[i]); used_skills.add(top)
        if len(seeds) == k:
            break
    for i in np.argsort(-rarity):                                      # top up if skills ran out
        if len(seeds) == k:
            break
        if people[i] not in seeds:
            seeds.append(people[i])
    return seeds


def auto_form(people: list[Person], scorer: TeamScorer, template: TeamSpec,
              existing: list[tuple[TeamSpec, list[Person]]] | None = None,
              time_budget_ms: int = 300, seed: int = 0) -> FormationResult:
    rng = random.Random(seed)
    teams: list[FormedTeam] = [FormedTeam(s, list(m), 0.0) for s, m in (existing or [])]
    locked = {p.id for t in teams for p in t.members}                  # existing members never move
    free = [p for p in people if p.id not in locked]

    open_slots = sum(t.spec.capacity - len(t.members) for t in teams)
    n_new = max(0, math.ceil((len(free) - open_slots) / template.capacity))
    if n_new and free:
        for i, s in enumerate(_rarity_seeds(free, scorer, template, n_new)):
            spec = dataclasses.replace(template, id=f"{template.id}-{i}")
            teams.append(FormedTeam(spec, [s], 0.0))
            free.remove(s)

    # ---- balanced greedy: weakest open team picks its best marginal-gain candidate
    closed: set[int] = set()
    while free:
        cands = [i for i, t in enumerate(teams) if i not in closed and len(t.members) < t.spec.capacity]
        if not cands:
            break
        ti = min(cands, key=lambda i: scorer.evaluate(teams[i].spec, teams[i].members).total)
        t = teams[ti]
        best, best_d = None, -math.inf
        for c in free:
            if scorer.eligible(t.spec, t.members, c):
                d = scorer.delta(t.spec, t.members, c)
                if d > best_d:
                    best, best_d = c, d
        if best is None:
            closed.add(ti)
            continue
        t.members.append(best)
        free.remove(best)

    def util(t: FormedTeam) -> float:
        return scorer.evaluate(t.spec, t.members).total

    for t in teams:
        t.utility = util(t)
    greedy_obj = sum(t.utility for t in teams)

    # ---- local search: swaps/moves of non-locked members, simulated annealing early on
    deadline = time.perf_counter() + time_budget_ms / 1000
    swaps, temp = 0, 0.02
    best_obj, best_snapshot = greedy_obj, [(list(t.members), t.utility) for t in teams]
    while time.perf_counter() < deadline and len(teams) > 1:
        a, b = rng.sample(range(len(teams)), 2)
        A, B = teams[a], teams[b]
        movable_a = [p for p in A.members if p.id not in locked]
        if not movable_a:
            continue
        x = rng.choice(movable_a)
        movable_b = [p for p in B.members if p.id not in locked]
        y = rng.choice(movable_b) if movable_b and (len(B.members) >= B.spec.capacity or rng.random() < 0.7) else None
        new_a = [p for p in A.members if p is not x] + ([y] if y else [])
        new_b = [p for p in B.members if p is not y] + [x]
        if len(new_b) > B.spec.capacity or not new_a:
            continue
        if any(scorer.social.is_blocked(x.id, m.id) for m in new_b if m is not x) or \
           (y and any(scorer.social.is_blocked(y.id, m.id) for m in new_a if m is not y)):
            continue
        ua, ub = scorer.evaluate(A.spec, new_a).total, scorer.evaluate(B.spec, new_b).total
        gain = ua + ub - A.utility - B.utility
        if gain > 1e-9 or (temp > 1e-4 and rng.random() < math.exp(gain / temp)):
            A.members, B.members, A.utility, B.utility = new_a, new_b, ua, ub
            swaps += 1
            obj = sum(t.utility for t in teams)
            if obj > best_obj + 1e-12:
                best_obj, best_snapshot = obj, [(list(t.members), t.utility) for t in teams]
        temp *= 0.995

    # annealing may accept worse moves; always return the best configuration seen
    for t, (members, u) in zip(teams, best_snapshot):
        t.members, t.utility = members, u
    return FormationResult(teams, free, best_obj, greedy_obj, swaps)
