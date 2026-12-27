import { describe, expect, it } from "vitest";
import { groupLevels } from "./OrderBook";

describe("decimal book grouping", () => {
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
