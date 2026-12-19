import { expect, it } from "vitest";
import { screenMarkets, initialFilters } from "./MarketScanner";
import { btc } from "./fixtures.testdata";
import { rankTraders, type Listing } from "./Community";

it("shares the same filters and excludes paused or missing quotes from movers", () => {
  const loss = { ...btc, symbol: "LOSS", change_pct: -5 };
  const closed = { ...btc, symbol: "CLOSE", open: false, change_pct: 20 };
  const missing = { ...btc, symbol: "MISS", observed_at: 0, change_pct: 0, open: false };
  const markets = [btc, closed, missing, loss];
  const losers = { ...initialFilters, threshold: 5, direction: "losers" as const };
  expect(screenMarkets(markets, "", losers, false)).toEqual([loss]);
  expect(screenMarkets(markets, "", { ...losers, view: "heat" }, false)).toEqual([loss]);
  const movers = { ...initialFilters, view: "moves" as const };
  expect(screenMarkets(markets, "", movers, false)).toEqual([loss, btc]);
  expect(screenMarkets(markets, "", movers, true)).toEqual([]);
  expect(screenMarkets(markets, "BTC", movers, false)).toEqual([btc]);
  expect(markets[0]).toBe(btc);
});

it("keeps missing results below losses and orders wins by closed observations", () => {
  const a: Listing = { id: "a", alias: "alpha", symbol: "BTCUSDT", template: "dca", params: {},
    started_at: 1, followers: 8, holding: true, mine: false, performance: null };
  const b = { ...a, alias: "B", followers: 4, performance: { fills: 9, wins: 3, exits: 5, realized_pct: -2 } };
  const c = { ...a, alias: "C", followers: 5, performance: { fills: 32, wins: 5, exits: 10, realized_pct: 3 } };
  const rows = [a, b, c];
  expect(rankTraders(rows, "return")).toEqual([c, b, a]);
  expect(rankTraders(rows, "win")).toEqual([b, c, a]);
  expect(rankTraders(rows, "followers")).toEqual([a, c, b]);
  expect(rows[0]).toBe(a);
});
