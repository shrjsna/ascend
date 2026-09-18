from conftest import be, des, fe, mlp, spec

from ascend_match import Person, auto_form


def test_coverage_is_submodular(scorer):
    s = spec()
    first = scorer.delta(s, [be()], fe("fe1"))
    second = scorer.delta(s, [be(), fe("fe1")], fe("fe2"))
    assert second < first


def test_scores_are_team_specific(scorer):
    """Same pool, different teams -> different top candidate (what the team is missing)."""
    pool = [fe("f"), be("b"), mlp("m"), des("d")]
    needs_ml = scorer.suggest(spec("A"), [fe("x1"), be("x2"), des("x3")], pool, k=4)
    needs_fe = scorer.suggest(spec("B"), [be("y1"), mlp("y2"), des("y3")], pool, k=4)
    assert needs_ml[0].person_id == "m"
    assert needs_fe[0].person_id == "f"
    assert needs_ml[0].role == "ml"


def test_hungarian_prefers_complementary_roles(scorer):
    s = spec()
    assert scorer.evaluate(s, [fe("a"), be("b")]).role > scorer.evaluate(s, [fe("a"), fe("b")]).role


def test_must_have_gate(scorer):
    s = spec()
    torch_only = Person("t", {"pytorch": 0.9})
    with_python = mlp("p")
    assert scorer.delta(s, [fe()], with_python) > scorer.delta(s, [fe()], torch_only)


def test_blocked_users_are_excluded(scorer, social):
    social.block("m", "x1")
    res = scorer.suggest(spec(), [fe("x1")], [mlp("m"), be("b")])
    assert "m" not in {r.person_id for r in res}


def test_social_tie_boosts_identical_candidate(scorer, social):
    social.add("friend", "x1", "teammate_rated_high")
    res = scorer.suggest(spec(), [fe("x1")], [mlp("friend"), mlp("stranger")])
    assert res[0].person_id == "friend"
    assert any("worked with" in r for r in res[0].reasons)


def test_reciprocal_preferences(scorer):
    wants_ml = mlp("a", preferred_roles=("ml",))
    wants_design = mlp("b", preferred_roles=("design",))
    res = scorer.suggest(spec(), [fe("x")], [wants_design, wants_ml])
    assert res[0].person_id == "a"


def test_popularity_dampening(scorer):
    busy = mlp("busy", pending_requests=30)
    calm = mlp("calm")
    res = scorer.suggest(spec(), [fe("x")], [busy, calm])
    assert res[0].person_id == "calm"


def test_capacity_and_mode_filters(scorer):
    full = [fe("a"), be("b"), mlp("c"), des("d")]
    assert scorer.suggest(spec(), full, [fe("z")]) == []
    offline_team = spec(mode="offline")
    assert scorer.suggest(offline_team, [fe("a")], [mlp("o", mode="online")]) == []


def _pool(n_each=4):
    people = []
    for i in range(n_each):
        people += [fe(f"fe{i}", college=f"c{i % 3}"), be(f"be{i}", college=f"c{(i + 1) % 3}"),
                   mlp(f"ml{i}", college=f"c{(i + 2) % 3}"), des(f"ds{i}", college=f"c{i % 2}")]
    return people


def test_auto_form_assigns_everyone_with_balanced_roles(scorer):
    people = _pool(4)
    res = auto_form(people, scorer, spec("auto"), time_budget_ms=300)
    assert not res.unassigned
    assert sorted(len(t.members) for t in res.teams) == [4, 4, 4, 4]
    assert res.objective >= res.greedy_objective - 1e-9
    for t in res.teams:   # each team should end up with one of each role archetype
        prefixes = sorted(p.id[:2] for p in t.members)
        assert prefixes == ["be", "ds", "fe", "ml"], prefixes


def test_auto_form_respects_blocks(scorer, social):
    people = _pool(3)
    social.block("fe0", "be0")
    social.block("ml1", "ds1")
    res = auto_form(people, scorer, spec("auto2"), time_budget_ms=200)
    for t in res.teams:
        ids = {p.id for p in t.members}
        assert not ({"fe0", "be0"} <= ids) and not ({"ml1", "ds1"} <= ids)


def test_auto_form_keeps_existing_members(scorer):
    existing_spec = spec("existing")
    existing = [(existing_spec, [fe("keep1"), be("keep2")])]
    people = [fe("keep1"), be("keep2")] + _pool(2)
    res = auto_form(people, scorer, spec("auto3"), existing=existing, time_budget_ms=200)
    ex = next(t for t in res.teams if t.spec.id == "existing")
    assert {"keep1", "keep2"} <= {p.id for p in ex.members}
