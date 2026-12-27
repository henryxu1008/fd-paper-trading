import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ChartGroup, Pane } from "./ChartPane";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { useLanguage } from "./language";
import TradingChart from "./TradingChart";

const account = { portfolio: wallet, signedIn: true, walletFailed: false };
vi.mock("./data", () => ({ useExchange: () => account }));

// Exercise the chart adapter and real order-line renderer. Playwright covers
// the browser canvas, toolbar keyboard access and pointer events.
function createPane() {
  const scale = {
    width: () => 400, getVisibleLogicalRange: () => null,
    subscribeVisibleLogicalRangeChange: vi.fn(), unsubscribeVisibleLogicalRangeChange: vi.fn(),
    subscribeSizeChange: vi.fn(), unsubscribeSizeChange: vi.fn(),
  };
  const series = {
    setData: vi.fn(), attachPrimitive: vi.fn(), priceToCoordinate: vi.fn(() => 80),
    createPriceLine: vi.fn(line => line), removePriceLine: vi.fn(),
  };
  return {
    series, timeScale: () => scale, addLineSeries: () => series, addHistogramSeries: () => series,
    addCandlestickSeries: () => series, addAreaSeries: () => series, remove: vi.fn(),
    subscribeCrosshairMove: vi.fn(), unsubscribeCrosshairMove: vi.fn(),
    setCrosshairPosition: vi.fn(), clearCrosshairPosition: vi.fn(),
  };
}
const panes: ReturnType<typeof createPane>[] = [];
vi.mock("lightweight-charts", async original => ({
  ...await original<typeof import("lightweight-charts")>(),
  createChart: () => {
    const pane = createPane();
    panes.push(pane);
    return pane;
  },
}));

beforeEach(() => {
  panes.length = 0;
  account.signedIn = true;
  account.walletFailed = false;
  useLanguage.getState().set("zh");
});
afterEach(cleanup);

it("only annotates a fresh local primary, removing lines when hidden, disconnected or leaving the account", () => {
  const chart = (paper = true, compact = false) => <MemoryRouter>
    <TradingChart market={{ ...btc }} detail={quotes.detail!} paper={paper} compact={compact} product="spot" />
  </MemoryRouter>;
  const { rerender } = render(chart());
  const main = panes[0].series;
  expect(main.createPriceLine).toHaveBeenCalledWith(expect.objectContaining({ price: 49000 }));
  rerender(chart());
  expect(main.createPriceLine).toHaveBeenCalledTimes(1);
  const toggle = screen.getByRole("button", { name: "委托与持仓线" });
  fireEvent.click(toggle);
  expect(main.removePriceLine).toHaveBeenCalledTimes(1);
  fireEvent.click(toggle);
  expect(main.createPriceLine).toHaveBeenCalledTimes(2);
  account.walletFailed = true;
  rerender(chart());
  expect(main.removePriceLine).toHaveBeenCalledTimes(2);
  account.walletFailed = false;
  rerender(chart(false));
  expect(screen.queryByRole("button", { name: "委托与持仓线" })).toBeNull();
  rerender(chart(true, true));
  account.signedIn = false;
  rerender(chart());
  expect(screen.queryByRole("button", { name: "委托与持仓线" })).toBeNull();
  for (const pane of panes.slice(1)) expect(pane.series.createPriceLine).not.toHaveBeenCalled();
});

it("matches time, not price or index, and never substitutes another bar for a missing timestamp", () => {
  const group = new ChartGroup();
  const bar = { time: 900, open: "90", high: "100", low: "80", close: "99", volume: 1 };
  const candles = [bar, { ...bar, time: 1200 }];
  const common = { group, precision: 2 };
  render(<>
    <Pane mode="candles" candles={candles} lines={[]} {...common} />
    <Pane mode="area" candles={[{ ...bar, time: 1200, close: "45" }]} lines={[]} {...common} />
    <Pane mode="ATR" candles={candles} lines={[{ label: "ATR14", color: "red", values: [8] }]} {...common} />
  </>);
  const [main, peer, study] = panes;
  const hover = (time?: number) => act(() => main.subscribeCrosshairMove.mock.calls[0][0]({ time, sourceEvent: {} }));
  hover(900);
  expect(screen.getByText("该时刻无 K 线")).toBeVisible();
  expect(peer.clearCrosshairPosition).toHaveBeenCalled();
  expect(study.setCrosshairPosition).not.toHaveBeenCalled();
  hover(1200);
  expect(peer.setCrosshairPosition).toHaveBeenCalledWith(45, 1200, peer.series);
  expect(study.setCrosshairPosition).toHaveBeenCalledWith(8, 1200, study.series);
  expect(screen.getByText("C 45")).toBeVisible();
  hover();
  expect(screen.queryByText("C 45")).toBeNull();
  expect(study.clearCrosshairPosition).toHaveBeenCalled();
});

it("disarms an unfinished chart draft when trading is temporarily unavailable", () => {
  const choose = vi.fn();
  const view = (enabled: boolean) => <MemoryRouter>
    <TradingChart market={btc} detail={quotes.detail!} paper product="spot" choose={enabled ? choose : undefined} />
  </MemoryRouter>;
  const { rerender } = render(view(true));
  const trigger = () => screen.getByRole("button", { name: "图上触发价" });
  fireEvent.click(trigger());
  expect(trigger()).toHaveAttribute("aria-pressed", "true");
  rerender(view(false));
  rerender(view(true));
  expect(trigger()).toHaveAttribute("aria-pressed", "false");
  expect(choose).not.toHaveBeenCalled();
});
