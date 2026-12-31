import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { marketAllows } from "./estimate";
import { btc, quotes } from "./fixtures.testdata";
import { calculate } from "./indicators";
import { useLanguage } from "./language";
import { latestMarket, useQuoteClock } from "./marketSnapshot";
import { initialFilters, rankedMove, screenMarkets } from "./MarketScanner";
import { FeedNote, PublicFeedInfo, QuoteFeed, WindowNote } from "./QuoteFeed";
import type { Market, Snapshot } from "./types";
import { Change, Quote } from "./ui";

const coin: Market = { ...btc, source: "binance_spot", quality: "ok", age_seconds: 0 };
const gold: Market = { ...coin, source: "hyperliquid_xyz", reference: "xyz:GOLD",
  symbol: "XAUUSD", category: "commodities", change: null, change_pct: null, volume: null };
const fx: Market = { ...gold, source: "gtrade_fx", symbol: "AUDUSD", reference: "AUD/USD", category: "forex" };
const frame: Snapshot = { ...quotes, source: "trial_quotes", markets: [coin, gold, fx] };

it("explains closed windows, omitted FX volume and excludes stale, missing or partial moves", () => {
  const stats = { status: "ready", through: 1798640100, interval: "15m", count: 96, expected: 96 } as const;
  const live = { ...fx, statistics: stats, change_pct: 0 };
  const partial: Market = { ...live, statistics: { ...stats, status: "gap", count: 95 } };
  const view = render(<WindowNote market={live} />);
  expect(view.container).toHaveTextContent("15m");
  expect(view.container).toHaveTextContent("已收盘");
  expect(view.container).toHaveTextContent("外汇报价源未提供成交量");
  view.rerender(<WindowNote market={partial} compact />);
  expect(view.container).toHaveTextContent("95/96");
  const rows = [live, partial, { ...live, open: false }, gold, { ...live, change_pct: Number.NaN }];
  expect(rows.filter(row => rankedMove(row, false))).toEqual([live]);
  expect(screenMarkets(rows, "", { ...initialFilters, view: "moves" }, false)).toEqual([live]);
  expect(rankedMove(live, true)).toBe(false);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  useLanguage.getState().set("zh");
});

it("ages each provider independently across an unchanged or late snapshot, then accepts a fresh frame", () => {
  vi.useFakeTimers();
  const { result, rerender } = renderHook((snapshot: Snapshot) => useQuoteClock(snapshot), { initialProps: frame });
  const eligible = () => result.current!.markets.map(m => marketAllows(m, false));
  act(() => vi.advanceTimersByTime(5000));
  expect(eligible()).toEqual([true, true, true]);
  rerender(latestMarket(frame, { ...frame, time: frame.time - 1 }));
  act(() => vi.advanceTimersByTime(1000));
  expect(eligible()).toEqual([false, false, true]);
  expect(result.current!.markets[0]).toMatchObject({ age_seconds: 6, quality: "stale" });
  expect(marketAllows(result.current!.markets[0], true)).toBe(false);
  act(() => vi.advanceTimersByTime(4000));
  expect(eligible()).toEqual([false, false, true]);
  act(() => vi.advanceTimersByTime(1000));
  expect(eligible()).toEqual([false, false, false]);
  rerender({ ...frame, time: frame.time + 12 });
  expect(eligible()).toEqual([true, true, true]);
  expect(marketAllows({ ...btc, open: false, quality: "closed" }, true)).toBe(true);
  expect(marketAllows({ ...fx, open: false, quality: "closed" }, true)).toBe(false);
});

it("does not count missing changes as flat quotes or invent volume for VWAP", () => {
  expect(screenMarkets(frame.markets, "", initialFilters, false)).toEqual(frame.markets);
  expect(screenMarkets(frame.markets, "", { ...initialFilters, view: "moves" }, false)).toEqual([coin]);
  expect(screenMarkets(frame.markets, "", { ...initialFilters, direction: "gainers" }, false)).toEqual([coin]);
  expect(calculate("VWAP", [{ open: "1", low: "1", close: "1", high: "1", time: 1, volume: null }])).toEqual([]);
  const view = render(<Change market={fx} full />);
  expect(view.container.textContent).toBe("—");
});

it.each([
  ["waiting", "等待报价"], ["unavailable", "无数据源"], ["anomaly", "报价异常"], ["stale", "已延迟"], ["closed", "休市"],
] as const)("disables %s without claiming a zero price or synthetic fallback", (quality, label) => {
  const missing = quality === "waiting" || quality === "unavailable";
  const row = { ...coin, quality, source: missing ? quality : coin.source,
    price: missing ? "0" : coin.price, observed_at: missing ? 0 : coin.observed_at, open: false };
  const view = render(<><Quote market={row} /><QuoteFeed market={row} stale={false} /></>);
  expect(view.container).toHaveTextContent(label);
  expect(view.container).not.toHaveTextContent("合成");
  if (missing) expect(view.container.querySelector(".quote")).toHaveTextContent("—");
  expect(marketAllows(row, false)).toBe(false);
  expect(marketAllows(row, true)).toBe(false);
});

it.each([
  ["zh", "非商业", "估算值", "永续合约"], ["zh-TW", "非商業", "估算值", "永續合約"],
  ["en", "non-commercial", "estimates", "perpetual"], ["ja", "非商用", "参考値", "無期限契約"],
] as const)("explains contract marks, book provenance and attribution in %s", (language, license, simulated, perp) => {
  useLanguage.getState().set(language);
  const view = render(<><PublicFeedInfo />
    <FeedNote market={fx} stale={false} detail={{ ...quotes.detail!, book_kind: "simulated" }} />
    <FeedNote market={gold} stale={false} detail={{ ...quotes.detail!, book_kind: "public" }} />
  </>);
  for (const word of [license, simulated, perp, "xyz:GOLD", "AUD/USD", "gTrade", "Hyperliquid"]) {
    expect(view.container).toHaveTextContent(word);
  }
  expect(screen.getByText("Binance Spot")).toHaveAttribute("href", "https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only");
  expect(screen.getByText("CC BY-NC-SA 4.0")).toHaveAttribute("href", "https://creativecommons.org/licenses/by-nc-sa/4.0/");
});
