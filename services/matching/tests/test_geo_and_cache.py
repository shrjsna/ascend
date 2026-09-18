import random

from ascend_match import GeoIndex, TTLCache, haversine_km


def test_haversine_known_cities():
    # Bengaluru (12.9716, 77.5946) to Mysuru (12.2958, 76.6394) ~ 128 km straight line
    d = haversine_km(12.9716, 77.5946, 12.2958, 76.6394)
    assert 120 < d < 135


def test_geo_index_matches_brute_force_exactly():
    rng = random.Random(42)
    idx = GeoIndex()
    pts = []
    # 500 points scattered around Bengaluru (~150 km box)
    for i in range(500):
        lat = 12.97 + rng.uniform(-1.0, 1.0)
        lng = 77.59 + rng.uniform(-1.0, 1.0)
        idx.add(f"e{i}", lat, lng)
        pts.append((f"e{i}", lat, lng))

    for radius in (3.0, 10.0, 25.0, 60.0, 120.0):
        qlat, qlng = 12.9716, 77.5946
        got = idx.query(qlat, qlng, radius)
        expected = sorted(
            [(eid, haversine_km(qlat, qlng, la, lo)) for eid, la, lo in pts
             if haversine_km(qlat, qlng, la, lo) <= radius],
            key=lambda t: t[1],
        )
        assert [x[0] for x in got] == [x[0] for x in expected]


def test_ttl_cache_hit_stale_miss_and_refresh():
    now = [0.0]
    cache = TTLCache(max_entries=10, ttl_s=10.0, stale_s=20.0, clock=lambda: now[0])
    calls = [0]

    def compute():
        calls[0] += 1
        return f"v{calls[0]}"

    val, st = cache.get_or_compute("k", compute)
    assert (val, st) == ("v1", "miss")

    now[0] = 5.0
    val, st = cache.get_or_compute("k", compute)
    assert (val, st) == ("v1", "hit")
    assert calls[0] == 1

    # Past TTL (10) but within stale window (10 + 20 = 30) -> serves stale, queues refresh
    now[0] = 15.0
    val, st = cache.get_or_compute("k", compute)
    assert (val, st) == ("v1", "stale")
    assert cache.drain_refresh() == 1
    assert calls[0] == 2

    val, st = cache.get_or_compute("k", compute)
    assert (val, st) == ("v2", "hit")
