"""Manual evidence is scoped, redacted and independent of trading authorization."""
import json
from pathlib import Path

import pytest

from fd_paper_trading.paper_exchange import acceptance, access
from test_exchange_venue_execution import PATH, account, configure, desk, venue

NOW = 1800000000


@pytest.fixture
def evidence(monkeypatch, tmp_path):
    template = Path(__file__).parents[1] / "docs/paper-exchange/acceptance.example.json"
    data = json.loads(template.read_text(encoding="utf-8"))
    target, release = "private-target", "d" * 40
    monkeypatch.setenv("FD_EXCHANGE_TARGET", target)
    monkeypatch.setenv("FD_EXCHANGE_RELEASE", release)
    monkeypatch.setattr(access, "now", lambda: NOW)
    assert not acceptance.matrix(data, "public")["complete"]
    records = data["acceptance"]
    records.update(target=target, release=release, source="public")
    for item in records["checks"].values():
        item.update(passed=True, at=NOW - 1, reference="private-file", extra="private-entry")
        for metric in ("limit_ms", "rto_limit_ms"):
            if metric in item:
                item[metric] = 200
    path = tmp_path / "evidence.json"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(path))
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


async def test_target_matrix_never_grants_permission_or_exports_references(evidence, account):
    v = account
    report = await v.client.get(PATH + "/release-report", headers=v.auth)
    assert report.json()["acceptance"]["complete"]
    assert "private-" not in report.text and "d" * 40 not in report.text
    row = await desk(v)
    assert not row["writable"] and not row["armed"]
    v.client_stub.identity.assert_not_awaited()
    v.client_stub.place.assert_not_awaited()


@pytest.mark.parametrize(("key", "value"), [
    ("scope", "offline"), ("target", "another"), ("release", "e" * 40),
    ("source", "local_synthetic"), ("version", 5.5), ("checks", []),
])
def test_other_deployments_and_ci_cannot_count_as_field_acceptance(evidence, key, value):
    evidence["acceptance"][key] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and result["scope"] == "mismatch"
    assert all(c["status"] == "missing" for c in result["checks"])


@pytest.mark.parametrize(("key", "field", "value", "status"), [
    ("peak", "p95_ms", 201, "failed"), ("peak", "concurrency", 1, "failed"),
    ("failover", "duplicates", 1, "failed"), ("restore", "gap_seconds", 1, "failed"),
    ("restore", "rto_ms", 201, "failed"), ("restore", "unresolved", 1, "failed"),
    ("orders", "unverified", 2, "failed"), ("funds", "differences", False, "invalid"),
    ("shutdown", "unexpected_writes", 1, "failed"), ("rollback", "errors", -1, "invalid"),
    ("device", "at", NOW - acceptance.TTL, "expired"), ("device", "at", NOW + 1, "invalid"),
    ("device", "reference", " ", "invalid"), ("restore", "disposition", "private", "failed"),
])
def test_a_pass_flag_cannot_override_a_missing_measurement_or_failure(evidence, key, field, value, status):
    evidence["acceptance"]["checks"][key][field] = value
    result = acceptance.matrix(evidence, "public")
    assert not result["complete"] and "private" not in json.dumps(result)
    assert [c["status"] for c in result["checks"] if c["id"] == key] == [status]


def test_unreadable_evidence_is_not_an_error(tmp_path, monkeypatch):
    file = tmp_path / "evidence"
    monkeypatch.setenv("FD_VENUE_EVIDENCE_FILE", str(file))
    for value in (b"[]", b"\x00", b" " * acceptance.MAX_BYTES + b'{"backup":true}'):
        file.write_bytes(value)
        assert acceptance.read() == {}
