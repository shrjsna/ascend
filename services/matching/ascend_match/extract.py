"""Taxonomy-based skill extraction (reference for the Rust Aho-Corasick version)."""

from __future__ import annotations

import re
from collections import Counter

from .skill_graph import SkillGraph

_WORD = r"A-Za-z0-9+#"


class SkillExtractor:
    def __init__(self, graph: SkillGraph):
        self.graph = graph
        aliases = sorted(graph.aliases, key=len, reverse=True)      # leftmost-longest
        alt = "|".join(re.escape(a) for a in aliases)
        self._re = re.compile(rf"(?<![{_WORD}])({alt})(?![{_WORD}])", re.IGNORECASE)

    def extract(self, text: str) -> Counter:
        """Return {skill_slug: mention_count}."""
        return Counter(self.graph.aliases[m.group(1).lower()] for m in self._re.finditer(text))
