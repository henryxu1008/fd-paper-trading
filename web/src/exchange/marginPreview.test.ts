import { expect, it } from "vitest";
import { estimate, type Ticket } from "./estimate";
import { fitTier, projectedCross } from "./marginPreview";
import { btc, rules } from "./fixtures.testdata";
import type { AccountRisk } from "./types";

const ticket: Ticket = { market: { ...btc, ask: "50000" }, positive: true, product: "futures", duration: 300, offset: 0,
  rules: { ...rules, risk_tiers: [
    { limit: "50000", maintenance_rate: "0.005", max_leverage: 100 },
    { limit: "250000", maintenance_rate: "0.01", max_leverage: 50 },
  ] }, leverage: 100 };
const risk: AccountRisk = { cross_equity: "10020", cross_maintenance: "100", cross_ratio: "1",
  spendable: "2000", maintenance: "100", exposure: {}, notional: "1", isolated_margin: "0", warning: false, stale: false };

it("keeps existing higher leverage and never increases size to reach a tier", () => {
  expect(fitTier(ticket, "4", "25000", 100, "2000")).toBe("0.5");
  expect(fitTier(ticket, "0.2", "25000", 100, "2000")).toBe("0.2");
  expect(fitTier(ticket, "2", "50000", 100, "2000")).toBe("");
  expect(fitTier({ ...ticket, levels: [{ price: "50000", quantity: 0.1, total: 0.1 }] },
    "2", "0", 100, "2000")).toBe("0.1");
  const affordable = fitTier(ticket, "2", "0", 100, "31");
  expect(estimate(ticket, affordable).cash.lte(31)).toBe(true);
  expect(estimate(ticket, (Number(affordable) + 0.000001).toFixed(6)).cash.gt(31)).toBe(true);
});

it("projects fees and mark movement across the whole pool without spending reserved margin twice", () => {
  const tier = ticket.rules.risk_tiers![0];
  const ratio = projectedCross(risk, ticket, estimate(ticket, "1"), "1", tier);
  expect(ratio!.toFixed()).toBe("3.5");
  expect(projectedCross({ ...risk, stale: true }, ticket, estimate(ticket, "1"), "1", tier)).toBeUndefined();
  const crossed = { ...ticket, market: { ...ticket.market, ask: "50005" } };
  expect(projectedCross(risk, crossed, estimate(crossed, "1"), "1", tier)!.gt("3.5")).toBe(true);
});
