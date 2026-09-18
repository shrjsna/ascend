"""Type stubs for the Rust PyO3 native extension (`crates/ascend_core`)."""

class SkillMatcher:
    def __init__(self, aliases: list[tuple[str, int]]) -> None: ...
    def extract(self, text: str) -> list[int]: ...

class CandidatePool:
    def __init__(
        self,
        ids: list[str],
        skills: list[list[int]],
        goals: list[int],
        levels: list[int],
    ) -> None: ...
    def rank(
        self,
        needed: list[int],
        team_goals: int,
        team_avg_level: float,
        exclude: list[int],
        k: int,
    ) -> list[tuple[str, float, int]]: ...
