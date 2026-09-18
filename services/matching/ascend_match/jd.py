"""Resume <-> JD matching without an LLM: weighted soft coverage + ROI-ranked gap analysis."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

from .extract import SkillExtractor
from .skill_graph import LearningStep, SkillGraph

SECTION_WEIGHTS = [
    (re.compile(r"nice to have|preferred|bonus|good to have|plus\b|desirable", re.I), 0.4, False),
    (re.compile(r"requirement|qualification|must have|what you.?ll need|skills required|you have", re.I), 1.0, True),
    (re.compile(r"responsibilit|what you.?ll do|role|about the job", re.I), 0.7, False),
]
MUST_CUE = re.compile(r"\b(must|required|mandatory|strong|proficien\w*|expert\w*|solid)\b", re.I)
DEFAULT_SECTION = (0.7, False)
MUST_EPS = 0.15
GAP_THRESHOLD = 0.6


@dataclass
class Requirement:
    skill: str
    weight: float
    must: bool


@dataclass
class Gap:
    skill: str
    weight: float
    cover: float
    learn_cost: float
    roi: float
    path: list[LearningStep]


@dataclass
class MatchResult:
    score: float                      # 0..1 final
    coverage: float                   # weighted soft coverage
    must_gate: float                  # geometric-mean must-have gate
    per_skill: list[tuple[str, float, float, bool]]   # (skill, weight, cover, must)
    gaps: list[Gap] = field(default_factory=list)


def _is_header(line: str) -> bool:
    s = line.strip()
    return 0 < len(s) <= 60 and (s.endswith(":") or s.startswith("#") or s.isupper() or len(s.split()) <= 5)


def parse_jd(text: str, extractor: SkillExtractor, idf: dict[str, float] | None = None) -> list[Requirement]:
    section_w, section_must = DEFAULT_SECTION
    acc: dict[str, list] = {}           # skill -> [max_weight, count, must]
    for line in text.splitlines():
        if not line.strip():
            continue
        if _is_header(line):
            for pat, w, must in SECTION_WEIGHTS:
                if pat.search(line):
                    section_w, section_must = w, must
                    break
        found = extractor.extract(line)
        if not found:
            continue
        cue = bool(MUST_CUE.search(line))
        for skill, cnt in found.items():
            w = section_w * (idf.get(skill, 1.0) if idf else 1.0)
            a = acc.setdefault(skill, [0.0, 0, False])
            a[0] = max(a[0], w)
            a[1] += cnt
            a[2] = a[2] or (section_must and section_w >= 1.0) or (cue and section_w > 0.4)
    return [Requirement(s, w * (1 + 0.25 * math.log(c)), m) for s, (w, c, m) in acc.items()]


def match(person_skills: dict[str, float], reqs: list[Requirement], graph: SkillGraph,
          with_gaps: bool = True, max_gaps: int = 8) -> MatchResult:
    if not reqs:
        return MatchResult(0.0, 0.0, 1.0, [])
    levels = graph.levels(person_skills)
    cover_all = graph.soft_cover(levels)
    idx = np.array([graph.idx[r.skill] for r in reqs])
    w = np.array([r.weight for r in reqs])
    must = np.array([r.must for r in reqs])
    cover = cover_all[idx]

    coverage = float((w * cover).sum() / w.sum())
    gate = float(np.prod(MUST_EPS + (1 - MUST_EPS) * cover[must]) ** (1 / must.sum())) if must.any() else 1.0
    per_skill = sorted(((r.skill, r.weight, float(c), r.must) for r, c in zip(reqs, cover)),
                       key=lambda t: -t[1])
    result = MatchResult(coverage * gate, coverage, gate, per_skill)

    if with_gaps:
        costs, pred = graph.learning_costs(levels)
        gaps = []
        for r, c, j in zip(reqs, cover, idx):
            if c >= GAP_THRESHOLD:
                continue
            weight = r.weight * (1.5 if r.must else 1.0)
            lc = float(costs[j])
            gaps.append(Gap(r.skill, r.weight, float(c), lc, weight * (1 - c) / max(lc, 0.1),
                            graph.learning_path(pred, int(j), levels)))
        gaps.sort(key=lambda g: -g.roi)
        result.gaps = gaps[:max_gaps]
    return result
