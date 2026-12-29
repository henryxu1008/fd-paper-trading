"""Do not promote partial coverage or incomplete target evidence."""
from pathlib import Path

import pytest


@pytest.fixture
def capacity(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import exchange_capacity
    return exchange_capacity


@pytest.mark.parametrize("profile,goal", [
    ("soak", "first_order_goal"), ("scale", "scale_recovery"), ("endurance", "endurance_recovery")
])
def test_coverage_and_target_are_independent_requirements(capacity, profile, goal):
    target = capacity.PROFILES[profile]
    peaks = [target.active] * target.rounds
    observed = {"http": {"round_peaks": peaks}, goal: {"achieved": True}}
    assert capacity.acceptance(profile, observed)["passed"]
    peaks[1:] = [1] * (target.rounds - 1)
    single = capacity.acceptance(profile, observed)
    assert not single["passed"] and single["achieved_rounds"] == 1
    assert single["failures"] == ["concurrency_coverage"]
    observed.pop(goal)
    assert capacity.acceptance(profile, observed)["failures"] == ["concurrency_coverage", goal]
    peaks[:] = [target.active] * target.rounds
    for flag in (False, None, 1, "true"):
        observed[goal] = {"achieved": flag}
        assert capacity.acceptance(profile, observed)["failures"] == [goal]
