"""Venue scan parity, bounds, authorization, and independence from trading."""

import asyncio
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from fd_paper_trading.api.errors import APIError
from fd_paper_trading.api.routes.exchange_strategies import Scan
from fd_paper_trading.paper_exchange import strategies, workshop
from fd_paper_trading.paper_exchange.leaders import STEP, WINDOW
from fd_paper_trading.paper_exchange.tape import SYNTHETIC
from test_paper_exchange import BASE, NOW, venue, wallet

END = NOW - NOW % STEP
DCA = {"symbol": "BTCUSDT", "template": "dca", "budget": "5000",
       "params": {"quantity": 0.001, "interval_bars": 3}}
GRID = {"interval_bars": [2, 3, 5, 7, 59]}


async def test_dca_scan_fetches_once_and_preserves_each_utc_counter():
    tape = Mock(name="tape")
    tape.name = "public"
    bars = await asyncio.to_thread(SYNTHETIC.completed, "BTCUSDT", END, 190)
    tape.completed.side_effect = lambda symbol, end, count: bars[-count:]
    result = await workshop.scan(tape, {**DCA, "grid": GRID}, END)
    tape.completed.assert_called_once()
    assert result["source"] == "public" and result["in_sample"] is True
    assert result["start"] == END - WINDOW and result["end"] == END
    rows = result["rows"]
    assert len(rows) == len(GRID["interval_bars"])
    assert rows == sorted(rows, key=lambda row: -row["stats"]["return_pct"])
    for row in rows:
        single = await strategies.backtest(SYNTHETIC, {**DCA, "params": row["params"]}, END)
        assert row["equity"] == single["equity"]
        assert row["stats"] == {k: single[k] for k in row["stats"]}
        assert Decimal(row["stats"]["fees"]) > 0
        assert len(row["equity"]) == 127
    # Refuse gaps, including gaps in the longest candidate's warm-up.
    bars = [dict(bar) for bar in bars]
    window = tape.completed.call_args.args[-1]
    bars[-window]["time"] -= 1
    with pytest.raises(APIError, match="completed candles"):
        await workshop.scan(tape, {**DCA, "grid": GRID}, END)


@pytest.mark.parametrize("grid", [
    {"interval_bars": [1, 1.0]}, {"interval_bars": [1]}, {"interval_bars": [2, 61]},
    {"quantity": [0.001, 0.000001]}, {"quantity": [0.001, 99]}, {"bad": [2, 4]},
    {"interval_bars": [3, 4, 5, 6, 7], "quantity": [.001, .002, .003, .004, .005]},
])
async def test_invalid_grid_is_atomic(grid, monkeypatch):
    def fail(*args):
        pytest.fail("invalid grid reached replay")
    monkeypatch.setattr(strategies, "replay_score", fail)
    with pytest.raises(APIError) as raised:
        await workshop.scan(SYNTHETIC, {**DCA, "grid": grid}, END)
    assert raised.value.code == "invalid_strategy"


@pytest.mark.parametrize("payload", [
    {"source": "not allowed"}, {"grid": {"interval_bars": [True, 2]}},
    {"grid": {"quantity": [float("nan"), .001]}}, {"grid": {"quantity": [1, "2"]}},
    {"grid": {"interval_bars": []}}, {"grid": {"interval_bars": list(range(25))}},
])
def test_grid_payload_only_accepts_bounded_finite_numbers(payload):
    with pytest.raises(ValidationError):
        Scan.model_validate({**DCA, "grid": GRID, **payload})


async def test_scan_concurrency_is_per_instance_and_survives_request_cancellation(monkeypatch):
    gate = workshop.Workshop()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def wait(*args):
        entered.set()
        await finish.wait()
        return {}

    monkeypatch.setattr(workshop, "scan", wait)
    owner, other = uuid4(), uuid4()
    request = asyncio.create_task(gate.run(owner, SYNTHETIC, {}, END))
    await entered.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    with pytest.raises(APIError) as duplicate:
        await gate.run(owner, SYNTHETIC, {}, END)
    assert duplicate.value.status_code == 429
    entered.clear()
    second = asyncio.create_task(gate.run(other, SYNTHETIC, {}, END))
    await entered.wait()
    with pytest.raises(APIError) as busy:
        await gate.run(uuid4(), SYNTHETIC, {}, END)
    assert busy.value.status_code == 429
    finish.set()
    await second
    assert not gate.pending
    await gate.run(owner, SYNTHETIC, {}, END)


async def test_authenticated_scan_has_no_wallet_or_order_side_effects(venue):
    url = BASE + "/strategies/scan"
    data = {**DCA, "template": "sma_cross", "params": {"quantity": .001},
            "grid": {"fast": [3, 6], "slow": [12, 24]}}
    assert (await venue.client.post(url, json=data)).status_code == 401
    before = await wallet(venue)
    venue.app.state.exchange_limiter = Mock()
    venue.app.state.exchange_limiter.allow.return_value = False
    response = await venue.client.post(url, headers=venue.auth, json=data)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    assert response.json()["end"] == END
    assert {(r["params"]["fast"], r["params"]["slow"]) for r in response.json()["rows"]} == {
        (3, 12), (3, 24), (6, 12), (6, 24)}
    applied = {k: v for k, v in data.items() if k != "grid"}
    applied["params"] = response.json()["rows"][0]["params"]
    actual = await venue.client.post(BASE + "/strategies/backtest", headers=venue.auth, json=applied)
    assert actual.status_code == 200, actual.text
    assert actual.json()["equity"] == response.json()["rows"][0]["equity"]
    invalid = {**data, "grid": {"fast": [3, 36], "slow": [12, 39]}}
    assert (await venue.client.post(url, headers=venue.auth, json=invalid)).status_code == 400
    assert (await venue.client.post(url, headers=venue.auth, json={**data, "source": "reject"})).status_code == 422
    venue.app.state.exchange_workshop.limiter = Mock()
    venue.app.state.exchange_workshop.limiter.allow.return_value = False
    assert (await venue.client.post(url, headers=venue.auth, json=data)).status_code == 429
    venue.app.state.exchange_limiter.allow.assert_not_called()
    assert await wallet(venue) == before
