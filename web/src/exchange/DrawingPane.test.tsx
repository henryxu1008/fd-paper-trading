import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { DrawingPane } from "./DrawingPane";
import { ChartGroup, linkedRange } from "./ChartPane";
import { maxDrawings, readDrawings, type ChartControls } from "./chartDrawings";
import { atPoint, calculate } from "./indicators";
import { btc, quotes } from "./fixtures.testdata";

vi.mock("./ChartPane", async importOriginal => ({
  ...await importOriginal<typeof import("./ChartPane")>(),
  Pane: ({ controls }: { controls: ChartControls }) =>
    <button onClick={() => controls.pick?.({ time: 12345, price: 49251 })}>Test point</button>,
}));

const scope = "chart-test";
const other = scope + ":other";
const candles = Array.from({ length: 240 }, (_, i) => ({
  time: 12345 + i * 60, open: String(100 + i), high: String(101 + i),
  low: String(99 + i), close: String(100 + i), volume: i === 0 ? 0 : 1,
}));
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const view = (key: string, choose = vi.fn()) =>
  <DrawingPane key={key} scope={key} choose={choose} detail={quotes.detail!} market={btc}
    positions={[]} mode="candles" lines={[]} group={new ChartGroup()} />;

afterEach(() => {
  cleanup();
  localStorage.removeItem(scope);
  localStorage.removeItem(other);
});

describe("chart interaction", () => {
  it.each([["图上下单", "limit"], ["图上触发价", "stop"]])("picks exactly one %s price, ignoring cancelled selections", (button, mode) => {
    const choose = vi.fn();
    render(view(scope, choose));
    click("Test point");
    click(button);
    fireEvent.keyDown(document, { key: "Escape" });
    click("Test point");
    expect(choose).not.toHaveBeenCalled();
    click(button);
    click("Test point");
    click("Test point");
    expect(choose).toHaveBeenCalledTimes(1);
    expect(choose).toHaveBeenCalledWith("49251.00", mode);
    expect(localStorage.getItem(scope)).toBeNull();
  });

  it("isolates sketches by scope and never stores an unfinished two-point tool", () => {
    const app = render(view(scope));
    click("趋势线");
    click("Test point");
    click("Test point");
    expect(screen.getByRole("status")).toHaveTextContent("请选择另一根 K 线");
    expect(readDrawings(scope)).toEqual([]);
    click("水平线");
    click("Test point");
    expect(readDrawings(scope)).toEqual([{ kind: "level", start: { time: 12345, price: 49251 } }]);
    app.rerender(view(other));
    expect(screen.getByLabelText("画线列表")).toHaveTextContent("0");
    app.rerender(view(scope));
    expect(screen.getByLabelText("画线列表")).toHaveTextContent("1");
    click("撤销画线");
    expect(readDrawings(scope)).toEqual([]);
  });

  it("rejects corrupt storage and bounds the number of objects crossing the chart API", () => {
    localStorage.setItem(scope, "{");
    expect(readDrawings(scope)).toEqual([]);
    const start = { time: 12345, price: 49000 };
    localStorage.setItem(scope, JSON.stringify([{}, null, { kind: "trend", start }, { kind: "fib", start, end: {} },
      { kind: "level", start: { ...start, price: -1 } }, { kind: "unknown", start }]));
    expect(readDrawings(scope)).toEqual([]);
    localStorage.setItem(scope, JSON.stringify(Array(80).fill({ kind: "level", start })));
    expect(readDrawings(scope)).toHaveLength(maxDrawings);
  });
});

describe("linked indicators", () => {
  it("aligns bars by common timestamps when a comparison feed has shorter history or missing sessions", () => {
    const range = { from: 83.5, to: 235.5 };
    const recent = candles.slice(-40);
    expect(linkedRange(range, candles, recent)).toEqual({ from: -116.5, to: 35.5 });
    expect(linkedRange(range, candles, candles.filter((_, i) => i !== 100))).toEqual({ from: 83.5, to: 234.5 });
    expect(linkedRange(range, candles, candles.slice(0, 10))).toBeNull();
  });

  it("uses warm-up whitespace and leaves a zero-volume VWAP undefined", () => {
    const [ema] = calculate("EMA", candles);
    expect(atPoint(ema, 10, candles.length)).toBeUndefined();
    expect(atPoint(ema, 11, candles.length)).toBeCloseTo(105.5);
    const [vwap] = calculate("VWAP", candles);
    expect(atPoint(vwap, 0, candles.length)).toBeUndefined();
    expect(atPoint(vwap, 2, candles.length)).toBe(101.5);
    const [atr] = calculate("ATR", candles);
    expect(atPoint(atr, 14, candles.length)).toBe(2);
    const [adx] = calculate("ADX", candles);
    expect(atPoint(adx, 239, candles.length)).toBe(100);
  });
});
