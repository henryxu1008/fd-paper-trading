import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { IChartApi, UTCTimestamp } from "lightweight-charts";
import { makeQueryClient } from "../test-utils";
import { ChartGroup } from "./ChartPane";
import { Comparison, comparisonMarkets } from "./Comparison";
import { btc, quotes } from "./fixtures.testdata";
import { useLanguage } from "./language";
import type { Detail, Market, Snapshot } from "./types";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../api/client", () => ({ api: { get } }));
const exchange = { snapshot: quotes, busy: false, checking: false, stale: false, awaiting: () => false, bookVersion: 0 };
vi.mock("./data", () => ({ useExchange: () => exchange }));
vi.mock("./TradingChart", () => ({
  default: ({ detail }: { detail: Detail }) => <output>{detail.symbol + "/" + detail.timeframe}</output>,
}));

const eth = { ...btc, symbol: "ETHUSDT", base: "ETH", price: "2000" };
const sol = { ...btc, symbol: "SOLUSDT", base: "SOL", price: "100" };
function frame(market: Market, timeframe: Detail["timeframe"] = "5m"): Snapshot {
  return { ...quotes, markets: [market], detail: { ...quotes.detail!, symbol: market.symbol, timeframe,
    candles: [{ time: 900, open: "10", high: "11", low: "9", close: "10", volume: 100 }] } };
}
function setup() {
  const client = makeQueryClient();
  const group = new ChartGroup();
  const patch = vi.fn();
  const board = (peer = eth, interval: Detail["timeframe"] = "5m") =>
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/trade/BTCUSDT?tf=5m&side=sell#order"]}>
        <Comparison markets={[btc, eth, sol]} desk={{ count: 2, peers: [peer.symbol, sol.symbol], patch }}
          group={group} product="spot" detail={frame(btc, interval).detail!} />
      </MemoryRouter>
    </QueryClientProvider>;
  return { board, client, patch };
}

beforeEach(() => {
  get.mockReset();
  useLanguage.getState().set("zh");
  Object.assign(exchange, { busy: false, checking: false, stale: false, awaiting: () => false, bookVersion: 0 });
});
afterEach(cleanup);

it("reserves later preferred markets before filling a missing slot in the four-pane layout", () => {
  const third = { ...btc, symbol: "XAUUSD", category: "commodities" as const };
  const peers = comparisonMarkets([eth, sol, third], {
    count: 4, peers: [btc.symbol, eth.symbol, sol.symbol], patch: vi.fn(),
  });
  expect(peers.map(m => m.symbol)).toEqual([third.symbol, eth.symbol, sol.symbol]);
});

it("keeps preview polls out of ticket data and promotes only the market and interval", async () => {
  const { board, client, patch } = setup();
  get.mockResolvedValue({ data: frame(eth) });
  const { rerender } = render(board());
  const link = await screen.findByRole("link", { name: "打开交易对 ETHUSDT · 设为主图" });
  expect(link).toHaveAttribute("href", "/trade/ETHUSDT?tf=5m");
  expect(client.getQueriesData({ queryKey: ["exchange", "markets", eth.symbol] })).toEqual([]);
  exchange.busy = true;
  rerender(board());
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("ETHUSDT/5m")).toBeVisible();
  exchange.busy = false;
  exchange.stale = true;
  rerender(board());
  expect(screen.queryByText("ETHUSDT/5m")).toBeNull();
  exchange.stale = false;
  exchange.awaiting = () => true;
  rerender(board());
  expect(screen.queryByRole("link")).toBeNull();
  exchange.awaiting = () => false;
  rerender(board());
  fireEvent.click(screen.getByRole("link"));
  expect(patch).toHaveBeenCalledTimes(1);
  expect(patch).toHaveBeenCalledWith({ peers: [btc.symbol, sol.symbol] });
});

it("discards cached, pending and cancelled responses across symbol and interval changes", async () => {
  const { board, client } = setup();
  client.setQueryData(["exchange", "markets", "comparison", quotes.source, eth.symbol, "5m", "spot", 0], frame(eth));
  get.mockReturnValueOnce(new Promise(() => {})).mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValue({ data: frame(sol, "1h") });
  const { rerender } = render(board());
  expect(screen.queryByRole("link")).toBeNull();
  rerender(board(sol));
  expect(get.mock.calls[0][1].signal.aborted).toBe(true);
  rerender(board(sol, "1h"));
  expect(get.mock.calls[1][1].signal.aborted).toBe(true);
  expect(await screen.findByText("SOLUSDT/1h")).toBeVisible();
  expect(screen.getByRole("link")).toHaveAttribute("href", "/trade/SOLUSDT?tf=1h");
});

it("clears a previously loaded peer as soon as the account context changes", async () => {
  const { board } = setup();
  get.mockResolvedValueOnce({ data: frame(eth) }).mockReturnValueOnce(new Promise(() => {}));
  const { rerender } = render(board());
  expect(await screen.findByText("ETHUSDT/5m")).toBeVisible();
  exchange.bookVersion++;
  rerender(board());
  expect(get).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("ETHUSDT/5m")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

it.each([
  { issue: "wrong source", data: { ...frame(eth), source: "public" } },
  { issue: "wrong symbol", data: frame(btc) },
  { issue: "wrong interval", data: frame(eth, "1h") },
  { issue: "missing quote", data: { ...frame(eth), markets: [btc] } },
])("hides a failed comparison ($issue) until a matching retry arrives", async ({ data }) => {
  get.mockResolvedValueOnce({ data }).mockResolvedValue({ data: frame(eth) });
  render(setup().board());
  const retry = await screen.findByRole("button", { name: "连接失败，重新加载" });
  expect(screen.queryByRole("link")).toBeNull();
  fireEvent.click(retry);
  expect(await screen.findByText("ETHUSDT/5m")).toBeVisible();
});

it("does not promote an expired quote, even when its candles remain available", async () => {
  get.mockResolvedValue({ data: frame({ ...eth, quality: "stale" }) });
  render(setup().board());
  expect(await screen.findByText("行情已过期，等待更新")).toBeVisible();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByText("ETHUSDT/5m")).toBeNull();
});

it("synchronizes a late pane and ignores stale pointer-leave and detached-pane events", () => {
  const group = new ChartGroup();
  function attach() {
    const chart = { timeScale: () => ({
      width: () => 500, getVisibleLogicalRange: () => null,
      subscribeVisibleLogicalRangeChange: vi.fn(), unsubscribeVisibleLogicalRangeChange: vi.fn(),
      subscribeSizeChange: vi.fn(), unsubscribeSizeChange: vi.fn(),
    }) } as unknown as IChartApi;
    const cursor = vi.fn();
    return { chart, cursor, ...group.connect(chart, document.createElement("div"), { cursor, bars: () => [] }) };
  }
  const main = attach();
  group.point(main.chart, 900 as UTCTimestamp);
  const peer = attach(), study = attach();
  expect(peer.cursor).toHaveBeenLastCalledWith(900);
  group.point(peer.chart, 1200 as UTCTimestamp);
  main.cursor.mockClear();
  group.point(main.chart);
  expect(main.cursor).toHaveBeenCalledWith(1200);
  expect(study.cursor).toHaveBeenLastCalledWith(1200);
  study.refresh();
  expect(study.cursor).toHaveBeenLastCalledWith(1200);
  peer.detach();
  group.point(peer.chart, 1800 as UTCTimestamp);
  expect(main.cursor).toHaveBeenLastCalledWith(undefined);
  expect(study.cursor).toHaveBeenLastCalledWith(undefined);
  main.detach();
  study.detach();
});
