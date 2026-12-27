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


async def test_adjacent_commands_replay_in_both_directions(venue, probe):
    v = venue
    v.clock.now = probe.TICK
    v.client.headers.update(v.auth)
    requests = [str(uuid4()) for _ in range(4)]
    for phase, entries, pending in probe.PHASES:
        await probe._orders(v.client, phase, requests)
        if phase in ("upgrade", "reupgrade"):
            await probe._check_mobile(v.client, phase, requests)
        report = (await v.client.post(BASE + "/accounting/reconcile")).raise_for_status().json()
        assert report["ok"] and report["sequence"] == entries
        open_orders = (await v.client.get(BASE + "/order-center", params={"view": "open"})).raise_for_status().json()
        assert len(open_orders["items"]) == pending
    assert [row["status"] for row in open_orders["items"]] == ["PENDING"]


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
    from exchange_resilience import BASELINE

    assert BASELINE != probe.ADJACENT
    assert probe.ADJACENT_SCHEMA in migrate.REVISIONS and probe.ADJACENT_SCHEMA != migrate.BASE
    with pytest.raises(ValueError, match="pinned"):
        probe.unpack_previous(tmp_path, "HEAD")
