import { expect, it } from "vitest";
import { panelTabs, panelCount, activityScope, receiptTab } from "./activityModel";
import { closePreview } from "./estimate";
import { btc, rules, wallet } from "./fixtures.testdata";
import type { OpenTrade, Result } from "./types";

const lot: OpenTrade = {
  id: "f", symbol: "BTCUSDT", product: "futures", side: "LONG", status: "ACTIVE", mark: "50000",
  entry_price: "49900", limit_price: null, liquidation_price: null, quantity: "1", collateral: "1000",
  plan: { funding: "-2" }, fee: "10", leverage: 50, strike: null, created_at: 1, expires_at: null, unrealized_pnl: "100",
};

it("scopes mobile tabs and badges by symbol, product and active status", () => {
  const view = { ...wallet, active: [lot, { ...lot, id: "other", symbol: "ETHUSDT" },
    { ...lot, id: "wait", status: "PENDING" as const }, { ...lot, id: "s", product: "spot" as const, status: "PENDING" as const }] };
  expect(panelCount(view, "futures", btc.symbol)).toBe(1);
  expect(panelCount(view, "spot", btc.symbol)).toBe(1);
  expect(panelCount(view, "options", btc.symbol)).toBe(0);
  expect(activityScope(view, btc.symbol, "futures").active.map(r => r.id)).toEqual(["f", "wait"]);
  expect(activityScope(view)).toBe(view);
  expect(panelTabs("options")).toEqual(["options"]);
  expect(receiptTab({ event: "HOLD" } as Result, "futures", btc.symbol)).toBe("orders");
  expect(receiptTab({ execution: { symbol: "ETHUSDT" } } as Result, "futures", btc.symbol)).toBeUndefined();
});

it("previews the executable quantity, fees and proportional allocations before partial close", () => {
  const preview = closePreview(lot, btc, rules, "1", [{ price: "50000", quantity: 0.5, total: 0.5 }])!;
  expect(preview.filled.toFixed()).toBe("0.5");
  expect(preview.left.toFixed()).toBe("0.5");
  expect(preview.fee.toFixed()).toBe("10");
  expect(preview.net.toFixed()).toBe("34");
  expect(closePreview({ ...lot, side: "SHORT" }, btc, rules, "0.25")!.net.lt(0)).toBe(true);
  expect(closePreview({ ...lot, fresh: false }, btc, rules, "1")).toBeUndefined();
  expect(closePreview(lot, btc, rules, "2")).toBeUndefined();
});
