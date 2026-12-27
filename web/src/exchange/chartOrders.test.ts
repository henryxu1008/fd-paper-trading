import { LineStyle } from "lightweight-charts";
import { expect, it, vi } from "vitest";
import { orderLines, renderOrderLines } from "./chartOrders";
import { btc, wallet } from "./fixtures.testdata";
import { translate } from "./language";
import type { OpenTrade, Product } from "./types";

function trade(id: string, changes: Partial<OpenTrade> = {}): OpenTrade {
  return {
    id, symbol: btc.symbol, product: "spot", side: "BUY", status: "PENDING", quantity: "0.01",
    mark: btc.price, entry_price: null, limit_price: "49900", liquidation_price: null,
    leverage: null, strike: null, expires_at: null, created_at: btc.observed_at,
    collateral: "499", fee: "0", unrealized_pnl: null, ...changes,
  };
}

const lines = (active: OpenTrade[], product: Product = "spot") =>
  orderLines({ ...wallet, holdings: [], active }, product, btc, translate.en);

it("only shows the current symbol and product, using entry for futures and strike for options", () => {
  const active = [
    trade("spot"),
    trade("other", { symbol: "ETHUSDT" }),
    trade("long", { product: "futures", side: "LONG", status: "ACTIVE", entry_price: "49100" }),
    trade("put", { product: "options", side: "PUT", status: "ACTIVE", strike: "50200", entry_price: "20" }),
  ];
  const portfolio = { ...wallet, active };
  expect(orderLines(portfolio, "spot", btc, translate.en)).toMatchObject([
    { title: "Avg. cost", price: 49000, pending: false },
    { title: "Buy · Limit", price: 49900, pending: true },
  ]);
  expect(orderLines(portfolio, "futures", btc, translate.en)).toMatchObject([
    { title: "Long · Entry", price: 49100, pending: false },
  ]);
  expect(orderLines(portfolio, "options", btc, translate.en)).toMatchObject([
    { title: "Put · Strike", price: 50200, pending: false },
  ]);
  expect(orderLines(undefined, "spot", btc, translate.en)).toEqual([]);
});

it("shows both OCO levels until the limit leg wins and drops already triggered stops", () => {
  const plan = { oco: true, oco_limit: "49900", stop_price: "50200" };
  expect(lines([trade("both", { plan })])).toMatchObject([
    { price: 49900, title: "Buy · Limit", pending: true },
    { price: 50200, title: "Buy · Stop", pending: true },
  ]);
  expect(lines([trade("limit", { plan: { ...plan, oco_leg: "limit" } })])).toMatchObject([
    { price: 49900, title: "Buy · Limit" },
  ]);
  const stop = trade("stop", { limit_price: null, plan: { stop_price: "50100" } });
  expect(lines([stop])).toMatchObject([{ price: 50100, title: "Buy · Stop" }]);
  expect(lines([{ ...stop, plan: { ...stop.plan, triggered_at: btc.observed_at } }])).toEqual([]);
});

it("aggregates identical levels without combining opposing sides or the average cost", () => {
  const active = [
    trade("first", { limit_price: "49000.00" }),
    trade("second", { limit_price: "49000" }),
    trade("opposite", { limit_price: "49000", side: "SELL" }),
  ];
  expect(orderLines({ ...wallet, active }, "spot", btc, translate.en).map(line => line.title))
    .toEqual(["Avg. cost", "Buy · Limit ×2", "Sell · Limit"]);
});

it("keeps the holding and the nearest pending levels within the six-label limit", () => {
  const active = ["49940", "49930", "49990", "49950", "49980", "49970", "49960"]
    .map(price => trade(price, { limit_price: price }));
  expect(orderLines({ ...wallet, active }, "spot", btc, translate.en).map(line => line.price))
    .toEqual([49000, 49990, 49980, 49970, 49960, 49950]);
  expect(lines(["0", "-1", "NaN", "Infinity"].map(price => trade(price, { limit_price: price })))).toEqual([]);
});

it("draws solid holdings and dashed orders and disposes only its own chart handles", () => {
  const series = {
    createPriceLine: vi.fn(() => Symbol("line")),
    removePriceLine: vi.fn(),
  };
  const chart = series as unknown as Parameters<typeof renderOrderLines>[0];
  const annotations = orderLines({ ...wallet, active: [trade("buy")] }, "spot", btc, translate.en);
  const dispose = renderOrderLines(chart, annotations);
  expect(series.createPriceLine).toHaveBeenNthCalledWith(1, expect.objectContaining({
    price: 49000, title: "Avg. cost", lineStyle: LineStyle.Solid, axisLabelVisible: true,
  }));
  expect(series.createPriceLine).toHaveBeenNthCalledWith(2, expect.objectContaining({
    price: 49900, title: "Buy · Limit", lineStyle: LineStyle.Dashed, axisLabelVisible: true,
  }));
  const replacement = renderOrderLines(chart, annotations.slice(0, 1));
  const [holding, order, next] = series.createPriceLine.mock.results.map(result => result.value);
  expect(series.removePriceLine).not.toHaveBeenCalled();
  dispose();
  expect(series.removePriceLine.mock.calls).toEqual([[holding], [order]]);
  replacement();
  expect(series.removePriceLine.mock.calls).toEqual([[holding], [order], [next]]);
});
