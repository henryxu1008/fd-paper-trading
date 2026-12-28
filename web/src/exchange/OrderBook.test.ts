import { describe, expect, it } from "vitest";
import { btc, quotes } from "./fixtures.testdata";
import { groupLevels, remainingDetail } from "./OrderBook";

describe("decimal book grouping", () => {
  it("applies only same-sample private usage before grouping, without modifying shared depth", () => {
    const sample = btc.observed_at + 10;
    const market = { ...btc, sample };
    const detail = { ...quotes.detail!, book: { bids: quotes.detail!.book.bids, asks: [
      { price: "50100.00", quantity: 0.4, total: 0.4 },
      { price: "50101.00", quantity: 0.3, total: 0.7 },
      { price: "50102.00", quantity: 0.1, total: 0.8 },
    ] } };
    const matching = {
      asks: { at: sample, sizes: { "50100": "0.4", "50101": "0.2" } },
      bids: { at: btc.observed_at, sizes: { [btc.bid]: "1" } },
    };
    const reduced = remainingDetail(detail, market, matching);
    expect(reduced.book.asks).toEqual([
      { price: "50101.00", quantity: 0.1, total: 0.1 },
      { price: "50102.00", quantity: 0.1, total: 0.2 },
    ]);
    expect(reduced.book.bids).toBe(detail.book.bids);
    expect(detail.book.asks[1].quantity).toBe(0.3);
    expect(remainingDetail(detail, { ...market, sample: sample + 1 }, matching)).toBe(detail);
    expect(remainingDetail(detail, { ...market, symbol: "OTHER" }, matching)).toBe(detail);
    expect(remainingDetail(detail, market)).toBe(detail);
  });
  it.each([
    [true, ["1.01", "1.10", "1.11"], "1.10", "1.20"],
    [false, ["1.19", "1.10", "1.09"], "1.10", "1.00"],
  ] as const)("rounds away from the spread and sums each level exactly (asks %s)", (asks, prices, near, far) => {
    const levels = prices.map((price, index) => ({ price, quantity: [0.1, 0.2, 0.3][index], total: [0.1, 0.3, 0.6][index] }));
    expect(groupLevels(levels, asks, 2, 10)).toEqual([
      { price: near, quantity: 0.3, total: 0.3 },
      { price: far, quantity: 0.3, total: 0.6 },
    ]);
    expect(groupLevels(levels, asks, 2, 1)).toBe(levels);
    expect(levels.map(l => l.price)).toEqual(prices);
  });
  it("does not offer a zero bid or synthesize depth for an empty book", () => {
    expect(groupLevels([{ price: "0.002", quantity: 1, total: 1 }], false, 3, 100)).toEqual([]);
    expect(groupLevels([], true, 2, 10)).toEqual([]);
  });
});
