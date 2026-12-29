"""Offline contracts for the pinned upgrade and rollback rehearsal."""
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fd_paper_trading.paper_exchange import migrate
from test_paper_exchange import BASE, venue


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import exchange_adjacent
    return exchange_adjacent


@pytest.mark.parametrize("previous_quick", [False, True])
async def test_adjacent_commands_replay_in_both_directions(venue, probe, previous_quick):
    v = venue
    v.clock.now = probe.TICK
    v.client.headers.update(v.auth)
    requests = [str(uuid4()) for _ in range(4)]
    revisions = []
    for phase, entries, pending in probe.PHASES:
        await probe._orders(v.client, phase, requests)
        revisions.append(await probe._check_mobile(v.client, phase, requests, previous_quick=previous_quick))
        report = (await v.client.post(BASE + "/accounting/reconcile")).raise_for_status().json()
        assert report["ok"] and report["sequence"] == entries
        open_orders = (await v.client.get(BASE + "/order-center", params={"view": "open"})).raise_for_status().json()
        assert len(open_orders["items"]) == pending
    assert [row["status"] for row in open_orders["items"]] == ["PENDING"]
    assert revisions == ([1, 2, 3, 3] if previous_quick else [0, 1, 0, 1])
    # A successful ledger replay alone cannot establish that user settings
    # survived a downgrade. Exercise the comparison on an altered revision.
    url = BASE + "/mobile/quick"
    settings = (await v.client.get(url)).raise_for_status().json()
    (await v.client.put(url, json=settings)).raise_for_status()
    with pytest.raises(RuntimeError, match="spot shortcuts"):
        await probe._check_mobile(v.client, "reupgrade", requests, previous_quick=previous_quick)


def test_adjacent_rejects_changed_evidence_with_unchanged_counts(probe):
    journal = [["1", "GRANT"], ["2", "BUY"], ["3", "HOLD"]]
    bar = ["local_synthetic", "BTCUSDT", "1d", 100, ["10", "11", "8", "9", "2"], 1, 110]
    snapshot = dict(revision=migrate.HEAD, entries=journal, bar=bar)
    source = SimpleNamespace(sql=lambda _: json.dumps(snapshot))
    initial = probe._checkpoint(source, None, migrate.HEAD, 3)
    journal.append(["4", "HOLD"])
    probe._checkpoint(source, initial, migrate.HEAD, 4)
    journal[1] = ["2", "CANCEL"]
    with pytest.raises(RuntimeError, match="rewrote prior evidence"):
        probe._checkpoint(source, initial, migrate.HEAD, 4)
    journal[1] = ["2", "BUY"]
    bar[-1] += 1
    with pytest.raises(RuntimeError, match="rewrote prior evidence"):
        probe._checkpoint(source, initial, migrate.HEAD, 4)
    bar[-1] = None
    with pytest.raises(RuntimeError, match="archive provenance"):
        probe._checkpoint(source, initial, migrate.HEAD, 4)
    with pytest.raises(RuntimeError, match="marker or ledger length"):
        probe._checkpoint(source, initial, migrate.BASE, 4)


def test_adjacent_preserves_historical_pin_and_rejects_arbitrary_refs(probe, tmp_path):
    from exchange_resilience import ADJACENT, ADJACENT_SCHEMA, BASELINE

    assert BASELINE != ADJACENT
    assert ADJACENT_SCHEMA in migrate.REVISIONS and ADJACENT_SCHEMA != migrate.BASE
    with pytest.raises(ValueError, match="pinned"):
        probe.unpack_previous(tmp_path, "HEAD")


async def test_measured_failover_fences_inflight_and_accepts_new_order(exchange_database_url, probe):
    import exchange_resilience

    result = await exchange_resilience.burst_and_failover(exchange_database_url)
    peak, failover = result["peak"], result["failover"]
    assert peak["concurrency"] == failover["replay"]["concurrency"] == 48
    assert peak["replays"] == 36 and failover["replay"]["replays"] == 48
    assert peak["ledger_effects"] == 12 and failover["fresh_effects"] == 1
    assert failover["first_write_ms"] >= failover["duration_ms"] > 0
    assert failover["inflight_http"] == failover["previous_http"] == 503


def test_adjacent_archived_schema_requires_one_head(probe, monkeypatch):
    import exchange_resilience as releases
    from exchange_resilience import ADJACENT

    seen = []

    def read(command, **kwargs):
        seen.append(command)
        return b'BASE = "venue_51"\nHEAD = "venue_833_integrity"\n'

    monkeypatch.setattr(releases.subprocess, "check_output", read)
    assert releases._previous_schema(ADJACENT) == "venue_833_integrity"
    assert seen == [["git", "show", ADJACENT + ":src/fd_paper_trading/paper_exchange/venue_revisions.py"]]
    monkeypatch.setattr(releases.subprocess, "check_output", lambda *a, **k: b'HEAD = "x"\nHEAD = "y"')
    with pytest.raises(releases.CheckoutError, match="unknown_previous_schema"):
        releases._previous_schema(ADJACENT)
