import pytest

from ascend_match import Person, Role, SkillExtractor, SkillGraph, SocialGraph, TeamScorer, TeamSpec


@pytest.fixture(scope="session")
def graph():
    return SkillGraph()


@pytest.fixture(scope="session")
def extractor(graph):
    return SkillExtractor(graph)


@pytest.fixture
def social():
    return SocialGraph()


@pytest.fixture
def scorer(graph, social):
    return TeamScorer(graph, social)


HACK_ROLES = [
    Role("frontend", {"react": 1.0, "typescript": 0.6, "tailwind": 0.3}),
    Role("backend", {"fastapi": 0.8, "postgresql": 0.7, "docker": 0.4}),
    Role("ml", {"pytorch": 1.0, "python": 0.6}, must=("python",)),
    Role("design", {"figma": 1.0, "ui_design": 0.7}),
]


def spec(team_id="t", roles=None, capacity=4, **kw):
    return TeamSpec(team_id, capacity, roles or HACK_ROLES, **kw)


def fe(i="fe", **kw):
    return Person(i, {"react": 0.9, "typescript": 0.8, "tailwind": 0.6}, **kw)


def be(i="be", **kw):
    return Person(i, {"fastapi": 0.9, "postgresql": 0.8, "docker": 0.6}, **kw)


def mlp(i="ml", **kw):
    return Person(i, {"python": 0.9, "pytorch": 0.9}, **kw)


def des(i="ds", **kw):
    return Person(i, {"figma": 0.9, "ui_design": 0.8}, **kw)
