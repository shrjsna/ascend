"""In-process TTL + LRU cache with stale-while-revalidate (reference for the Redis layer)."""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Hashable


@dataclass
class CacheStats:
    hits: int = 0
    stale: int = 0
    misses: int = 0
    evictions: int = 0

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.stale + self.misses
        return (self.hits + self.stale) / total if total else 0.0


@dataclass
class _Entry:
    value: Any
    stored_at: float


class TTLCache:
    def __init__(self, max_entries: int = 10_000, ttl_s: float = 300, stale_s: float = 600,
                 clock: Callable[[], float] = time.monotonic):
        self.max_entries, self.ttl, self.stale_window, self.clock = max_entries, ttl_s, stale_s, clock
        self._data: OrderedDict[Hashable, _Entry] = OrderedDict()
        self._refresh: dict[Hashable, Callable[[], Any]] = {}
        self.stats = CacheStats()

    def _put(self, key, value):
        self._data[key] = _Entry(value, self.clock())
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
            self.stats.evictions += 1

    def get_or_compute(self, key: Hashable, fn: Callable[[], Any]) -> tuple[Any, str]:
        """Returns (value, 'hit' | 'stale' | 'miss'). Stale values are served and queued for refresh."""
        e = self._data.get(key)
        now = self.clock()
        if e is not None:
            age = now - e.stored_at
            self._data.move_to_end(key)
            if age <= self.ttl:
                self.stats.hits += 1
                return e.value, "hit"
            if age <= self.ttl + self.stale_window:
                self.stats.stale += 1
                self._refresh[key] = fn            # single-flight: one refresh per key
                return e.value, "stale"
        self.stats.misses += 1
        value = fn()
        self._put(key, value)
        return value, "miss"

    def drain_refresh(self) -> int:
        """Run queued background refreshes (a worker task in production)."""
        jobs, self._refresh = self._refresh, {}
        for key, fn in jobs.items():
            self._put(key, fn())
        return len(jobs)

    def invalidate(self, predicate: Callable[[Hashable], bool]) -> int:
        dead = [k for k in self._data if predicate(k)]
        for k in dead:
            del self._data[k]
        return len(dead)
