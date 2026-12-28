"""The browser and isolated ledger exercise the same two-stage risk boundaries."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from test_exchange_risk import Samples, future
from test_paper_exchange import command, submit, venue, wallet

CASES = Path(__file__).parents[1] / "web/src/exchange/contract-tiers.testdata.json"


@pytest.mark.parametrize("case", json.loads(CASES.read_text(encoding="utf-8")),
                         ids=lambda row: f"{row['side']}-{row['basis']}")
async def test_isolated_ticket_agrees_with_executed_risk_tier(venue, case):
    tape = Samples(venue)
    mark = int(case["price"]) + (1 if case["side"] == "SHORT" else -1)
    tape.publish(0, mark, depth=case["depth"])
    await command(venue, "/assets", operation="deposit", amount="10000")
    await command(venue, "/assets", operation="transfer_in", amount="10000")
    terms = dict(side=case["side"], quantity=case["size"], limit_price=case["limit"], margin_mode="isolated")
    if case["leverage"] < 100:
        higher = 50 if case["leverage"] == 20 else 100
        denied = await submit(venue, future(**terms, leverage=higher), status=409)
        assert denied["error"]["code"] == "risk_limit"
    await submit(venue, future(**terms, leverage=case["leverage"]))
    positions = (await wallet(venue))["active"]
    [filled] = [row for row in positions if row["status"] == "ACTIVE"]
    assert Decimal(filled["entry_price"]) == Decimal(case["price"])
    assert Decimal(filled["quantity"]) == case["depth"]
    assert Decimal(filled["maintenance_rate"]) == Decimal(case["rate"])
    assert Decimal(filled["liquidation_price"]).quantize(Decimal(".00000001")) == Decimal(case["liquidation"])
    assert sum(Decimal(row["quantity"]) for row in positions) == Decimal(case["size"])
