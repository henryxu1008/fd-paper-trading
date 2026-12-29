"""The site approval is necessary but does not attest to any post-review load."""
import json
from copy import deepcopy

import pytest

from fd_paper_trading.paper_exchange import acceptance, release_check, site_plan
from test_exchange_acceptance import NOW, evidence, frozen_clock, observation


def stage(data, folder, *, percent=10, at=NOW + 90, decision="confirm"):
    site = data["acceptance"]
    peak = deepcopy(site["checks"]["peak"]["observation"])
    stability = dict(site["checks"]["soak"]["observation"], **observation(60, at - 1))
    peak.update(started_at=at - 50, at=at - 20, arrivals_by_third=[512] * 3)
    form = dict(percent=percent, at=at, reference="private-stage-" + str(percent), decision=decision)
    for name, record in [("capacity", peak), ("soak", stability), ("decision", form)]:
        (folder / f"{name}.json").write_text(json.dumps(record), encoding="utf8")
    return release_check.append_stage(data, folder, "public", at)


def status(data, at=NOW + 270):
    return acceptance.matrix(data, "public", now=at)["rollout"]


def test_incremental_reviews_are_ordered_separate_and_redacted(tmp_path, evidence):
    assert status(evidence) == {"state": "pending", "stages": [], "next_percent": 10}
    data = evidence
    for i, percent in enumerate((10, 50, 100), 1):
        data = stage(data, tmp_path, percent=percent, at=NOW + i * 90)
        result = status(data)
        assert len(result["stages"]) == i
        assert result["next_percent"] == {10: 50, 50: 100, 100: None}[percent]
        assert result["stages"][-1]["required_concurrency"] == {10: 4, 50: 16, 100: 32}[percent]
        assert result["stages"][-1]["required_rps"] == percent // 2
        assert result["stages"][-1]["measured_rps"] == 51
        assert "private-" not in json.dumps(result)
    assert result["state"] == "complete" and "rollout" not in evidence
    assert status(data, NOW + acceptance.TTL)["state"] == "blocked"
    assert status(data, NOW + 269)["state"] == "invalid"
    data["rollout"][0]["reference"] = "edited"
    assert status(data)["state"] == "invalid"
    data["rollout"][0].pop("digest")
    parent = data["acceptance"]["review"]["evidence_digest"]
    data["rollout"][0]["digest"] = site_plan.stage_digest(parent, data["rollout"][0])
    assert status(data)["state"] == "invalid"


@pytest.mark.parametrize("field,value,expected", [
    ("deployment", "wrong-release", "invalid"), ("seconds", 31, "invalid"),
    ("started_at", NOW, "invalid"), ("arrivals_by_third", None, "invalid"),
    ("arrivals_by_third", [512, 512, True], "invalid"), ("arrivals_by_third", [1536, 0, 0], "rate"),
    ("concurrency", 3, "concurrency"), ("replays", 1, "requests"), ("errors", 1, "requests"),
    ("clock_gap", True, "requests"), ("slow", True, "latency"),
    ("wrong_start", True, "invalid"), ("plan_digest", "f" * 64, "stability"),
])
def test_recomputes_the_original_windows_instead_of_trusting_operator_flags(
        tmp_path, evidence, field, value, expected):
    data = stage(evidence, tmp_path)
    record = data["rollout"][0]
    if field == "plan_digest":
        record["stability"][field] = value
    elif field == "wrong_start":
        record["stability"].update(observation(60, NOW + 60))
    elif field == "slow":
        buckets = record["capacity"]["counts"]
        buckets[buckets.index(1536)] = 0
        buckets[-2] = 1536
    else:
        record["capacity"][field] = value
    record.pop("digest")
    record["digest"] = site_plan.stage_digest(data["acceptance"]["review"]["evidence_digest"], record)
    result = status(data)
    if expected == "invalid":
        assert result["state"] == "invalid"
    else:
        assert result["state"] == "hold" and expected in result["stages"][0]["blockers"]
    assert result["next_percent"] is None
    with pytest.raises(ValueError):
        stage(data, tmp_path, percent=50, at=NOW + 180)


def test_offline_wrong_stage_and_unapproved_review_are_blocked(evidence, tmp_path):
    with pytest.raises(ValueError):
        stage(evidence, tmp_path, percent=50)
    assert status(dict(scope="offline", status="passed"))["state"] == "blocked"
    first = stage(evidence, tmp_path)
    with pytest.raises(ValueError):
        stage(first, tmp_path, percent=50)
    first["acceptance"]["review"]["disposition"] = "hold"
    assert status(first)["state"] == "blocked"


@pytest.mark.parametrize("decision,expected", [("confirm", 3), ("hold", 2), ("rollback", 2)])
def test_archive_is_append_only_and_never_activates_traffic(
        monkeypatch, tmp_path, evidence, capsys, decision, expected):
    stage(evidence, tmp_path, decision=decision)
    monkeypatch.setattr(acceptance, "time", lambda: NOW + 90)
    archive = tmp_path / "new-private.json"
    args = ["--source", "public", "--rollout", "--stage-folder", str(tmp_path), "--archive", str(archive)]
    assert release_check.main(args) == expected
    stdout = capsys.readouterr().out
    result = json.loads(stdout)
    assert result["site_complete"] and not result["complete"] and "private-" not in stdout
    saved = archive.read_bytes()
    assert release_check.main(args) == 2 and archive.read_bytes() == saved
    assert "rollout" not in acceptance.read()
    assert status(json.loads(saved))["state"] == ("pending" if decision == "confirm" else decision)
