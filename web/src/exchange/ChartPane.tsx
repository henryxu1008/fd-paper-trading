import { useLayoutEffect, useRef, useState, type PointerEvent } from "react";
import { replaceEqualDeep } from "@tanstack/react-query";
import {
  ColorType, CrosshairMode, LineStyle, createChart, type IChartApi, type ISeriesApi,
  type MouseEventParams, type Time, type UTCTimestamp,
} from "lightweight-charts";
import { useT } from "./language";
import { fmt, signed, tone, utc } from "./format";
import type { Candle } from "./types";
import { atPoint, cyan, type oscillators, type StudyLine } from "./indicators";
import { renderDrawings, type ChartControls, type Target } from "./chartDrawings";
import { renderOrderLines, type OrderLine } from "./chartOrders";

type PaneMode = "candles" | "area" | typeof oscillators[number];
type Overlay = ISeriesApi<"Line"> | ISeriesApi<"Histogram">;
const up = "#0ecb81", down = "#f6465d";
const sublabels = { MACD: "MACD (12,26,9)", KDJ: "KDJ (9,3,3)", RSI: "RSI", ATR: "ATR (14)", ADX: "ADX (14)" };

function digitsFor(mode: PaneMode, scale: number) {
  if (mode === "KDJ" || mode === "RSI" || mode === "ADX") return 2;
  return mode === "MACD" || mode === "ATR" ? scale + 1 : scale;
}

type Peer = { bars: () => Candle[]; cursor: (time?: Time) => void };

// Copy bar indexes only between panes of the same market. In comparison mode
// history lengths and trading sessions can differ, even at the same interval.
export function linkedRange(range: { from: number; to: number }, source: Candle[], target: Candle[]) {
  if (source === target) return range;
  const slots = new Map(target.map((bar, i) => [bar.time, i]));
  let first: number | undefined, last: number | undefined;
  for (let i = Math.max(0, Math.floor(range.from)); i <= Math.min(source.length - 1, Math.ceil(range.to)); i++) {
    const index = slots.get(source[i].time);
    if (index === undefined) continue;
    first ??= index - i;
    last = index - i;
  }
  return first === undefined || last === undefined ? null : { from: range.from + first, to: range.to + last };
}

export class ChartGroup {
  private charts = new Map<IChartApi, Peer>();
  private source?: IChartApi;
  private hover?: { chart: IChartApi; time: Time };

  point(chart: IChartApi, time?: Time) {
    // Zoom and hover have independent owners. A late pointer-leave on a
    // different panel must not clear a newer crosshair.
    const pane = this.charts.get(chart);
    if (!pane) return;
    if (time === undefined && this.hover?.chart !== chart) {
      if (this.hover) pane.cursor(this.hover.time);
      return;
    }
    this.hover = time === undefined ? undefined : { chart, time };
    for (const [peer, { cursor }] of this.charts) if (peer !== chart) cursor(time);
  }

  private sync(target: IChartApi) {
    const source = this.source;
    if (!source || source === target || !target.timeScale().width()) return;
    const range = source.timeScale().getVisibleLogicalRange();
    if (!range) return;
    const aligned = linkedRange(range, this.charts.get(source)!.bars(), this.charts.get(target)!.bars());
    const scale = target.timeScale();
    const previous = scale.getVisibleLogicalRange();
    if (aligned && (!previous || Math.abs(previous.from - aligned.from) > 0.01 || Math.abs(previous.to - aligned.to) > 0.01))
      scale.setVisibleLogicalRange(aligned);
  }

  connect(chart: IChartApi, el: HTMLElement, peer: Peer) {
    this.charts.set(chart, peer);
    const scale = chart.timeScale();
    // A linked zoom can itself emit range-change events after the next frame.
    // Only relay from the pane that owns the gesture, avoiding feedback loops.
    this.source ??= chart;
    const lead = () => { this.source = chart; };
    const change = () => {
      if (this.source === chart && scale.width())
        for (const other of this.charts.keys()) this.sync(other);
    };
    const refresh = () => {
      this.sync(chart);
      // A peer may have finished loading after the cursor stopped moving.
      if (this.hover && this.hover.chart !== chart) peer.cursor(this.hover.time);
    };
    el.addEventListener("pointerdown", lead, true);
    el.addEventListener("wheel", lead, { capture: true, passive: true });
    scale.subscribeVisibleLogicalRangeChange(change);
    scale.subscribeSizeChange(refresh);
    refresh();
    return {
      refresh,
      detach: () => {
        el.removeEventListener("pointerdown", lead, true);
        el.removeEventListener("wheel", lead, true);
        scale.unsubscribeVisibleLogicalRangeChange(change);
        scale.unsubscribeSizeChange(refresh);
        if (this.hover?.chart === chart) this.point(chart);
        this.charts.delete(chart);
        if (this.source === chart) this.source = this.charts.keys().next().value;
      },
    };
  }

  reset() {
    this.source = this.charts.keys().next().value;
    this.source?.timeScale().resetTimeScale();
    for (const chart of this.charts.keys()) {
      chart.priceScale("right").applyOptions({ autoScale: true });
      this.sync(chart);
    }
  }
}

function makePane(el: HTMLDivElement, mode: PaneMode, scale: number, group: ChartGroup, onTime: (time?: Time) => void) {
  const primary = mode === "area" || mode === "candles";
  const chart = createChart(el, {
    autoSize: true, width: el.clientWidth, height: el.clientHeight,
    layout: { background: { type: ColorType.Solid, color: "#0e1216" }, textColor: "#848e9c", fontSize: 11,
      fontFamily: 'Arial, "Microsoft YaHei", sans-serif', attributionLogo: primary },
    grid: { vertLines: { color: "#1b2229" }, horzLines: { color: "#1b2229" } },
    crosshair: { mode: CrosshairMode.Normal, vertLine: { color: "#767e8d" }, horzLine: { color: "#767e8d" } },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#292f36", barSpacing: 4, rightOffset: 3 },
    rightPriceScale: { borderColor: "#292f36", minimumWidth: 75, scaleMargins: { top: primary ? 0.16 : 0.24, bottom: 0.1 } },
    handleScroll: { vertTouchDrag: false },
  });
  const precision = digitsFor(mode, scale);
  const priceFormat = { type: "price" as const, precision, minMove: 10 ** -precision };
  const candle = mode === "candles" ? chart.addCandlestickSeries({
    upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false, priceFormat,
  }) : null;
  const area = mode === "area" ? chart.addAreaSeries({
    lineColor: cyan, lineWidth: 2, topColor: "#25b9d64a", bottomColor: "#25b9d600", priceFormat,
  }) : null;
  const overlays = new Map<string, Overlay>();
  let link: ReturnType<ChartGroup["connect"]> | undefined;
  const series = candle ?? area;
  let controls: ChartControls | undefined;
  let bars: Candle[] = [];
  let studies: StudyLine[] = [];
  const hover = (event: MouseEventParams) => {
    if (!event.sourceEvent && event.point) return;
    onTime(event.time);
    group.point(chart, event.time);
  };
  const cursor = (time?: Time) => {
    onTime(time);
    const index = bars.findIndex(b => b.time === time);
    if (time === undefined || index < 0 || !chart.timeScale().width()) return chart.clearCrosshairPosition();
    if (series) {
      // A newly mounted/hidden pane may not have a price scale yet.
      const price = Number(bars[index].close);
      if (series.priceToCoordinate(price) === null) return chart.clearCrosshairPosition();
      return chart.setCrosshairPosition(price, time, series);
    }
    // Indicators use their own scale and may have a shorter warmup history.
    for (const study of studies) {
      const line = overlays.get(study.label);
      const value = atPoint(study, index, bars.length);
      if (line && value !== undefined && Number.isFinite(value) && line.priceToCoordinate(value) !== null)
        return chart.setCrosshairPosition(value, time, line);
    }
    chart.clearCrosshairPosition();
  };
  const priceAt = (y: number) => {
    const price = series?.coordinateToPrice(y);
    return price == null ? 0 : Number(price.toFixed(scale));
  };
  const pick = (x: number, y: number) => {
    const { width, height } = chart.paneSize();
    if (!controls?.pick || !bars.length || x < 0 || y < 0 || x >= width || y >= height) return;
    const price = priceAt(y);
    const stamp = chart.timeScale().coordinateToTime(x);
    const time = typeof stamp === "number" ? stamp :
      (chart.timeScale().coordinateToLogical(x) ?? 0) <= 0 ? bars[0].time : bars[bars.length - 1].time;
    if (price > 0) controls.pick({ time, price });
  };
  chart.subscribeCrosshairMove(hover);

  function draw(data: Candle[], lines: StudyLine[]) {
    bars = data;
    studies = lines;
    const times = data.map(bar => bar.time as UTCTimestamp);
    candle?.setData(data.map((b, i) => ({ time: times[i], open: Number(b.open), high: Number(b.high),
      low: Number(b.low), close: Number(b.close) })));
    area?.setData(data.map((b, i) => ({ time: times[i], value: Number(b.close) })));
    for (const [name, series] of overlays) {
      if (!lines.some(s => s.label === name)) {
        chart.removeSeries(series);
        overlays.delete(name);
      }
    }
    for (const study of lines) {
      let series = overlays.get(study.label);
      if (!series) {
        const common = { color: study.color, priceLineVisible: false, lastValueVisible: false, priceFormat };
        series = study.bars ? chart.addHistogramSeries(common) :
          chart.addLineSeries({ ...common, lineWidth: 1, crosshairMarkerVisible: false });
        if (mode === "RSI" && !overlays.size) {
          for (const price of [30, 70]) {
            series.createPriceLine({ price, color: "#5e6673", lineWidth: 1, lineStyle: LineStyle.Dashed,
              axisLabelVisible: false, title: "" });
          }
        }
        overlays.set(study.label, series);
      }
      series.setData(times.map((time, i) => {
        const value = atPoint(study, i, times.length);
        if (value === undefined || !Number.isFinite(value)) return { time };
        return study.bars ? { time, value, color: value >= 0 ? up : down } : { time, value };
      }));
    }
    if (!link) link = group.connect(chart, el, { bars: () => bars, cursor });
    else link.refresh();
  }

  // Lightweight Charts asks primitives to refresh on price scale or viewport changes.
  // Keep DOM drag targets aligned even when scaling the vertical axis by hand.
  const handles = {
    updateAllViews() {
      if (!controls?.position || !series) return;
      const { width, height } = chart.paneSize();
      el.parentElement?.querySelectorAll<HTMLElement>(".chart-handle").forEach(handle => {
        const price = Number(handle.dataset.price);
        const y = series.priceToCoordinate(price);
        if (y === null || handle.dataset.drag) return;
        handle.style.width = width + "px";
        handle.style.top = Math.max(14, Math.min(height - 14, y)) + "px";
        handle.dataset.edge = y < 0 ? "↑" : y > height ? "↓" : "";
      });
    },
  };
  series?.attachPrimitive(handles);
  let clearDrawings: (() => void) | undefined;
  let first: number | undefined;
  function interact(next?: ChartControls) {
    if (!series) return;
    const redraw = next?.drawings !== controls?.drawings || next?.start !== controls?.start || first !== bars[0]?.time;
    first = bars[0]?.time;
    controls = next;
    if (redraw) {
      clearDrawings?.();
      clearDrawings = next && renderDrawings(chart, series, bars, next.drawings, next.start);
    }
    handles.updateAllViews();
  }
  let clearOrders: (() => void) | undefined;
  let previousOrders: OrderLine[] | undefined;
  function annotate(orders?: OrderLine[]) {
    if (replaceEqualDeep(previousOrders, orders) === previousOrders) return;
    previousOrders = orders;
    clearOrders?.();
    clearOrders = series && orders?.length ? renderOrderLines(series, orders) : undefined;
  }
  return { draw, priceAt, interact, pick, annotate, destroy: () => {
    clearOrders?.();
    link?.detach();
    chart.unsubscribeCrosshairMove(hover);
    chart.remove();
  } };
}

function DragHandle({ target, price, priceAt, change }: {
  target: Target; price: string; priceAt: (y: number) => number; change: ChartControls["change"];
}) {
  const t = useT();
  const [preview, setPreview] = useState<number>();
  const tp = target === "take_profit";
  const cancel = (event: PointerEvent<HTMLButtonElement>) => {
    const line = event.currentTarget.parentElement!;
    line.style.removeProperty("transform");
    delete line.dataset.drag;
    setPreview(undefined);
  };
  const atPointer = (event: PointerEvent<HTMLButtonElement>) => {
    const line = event.currentTarget.parentElement!;
    const distance = event.clientY - Number(line.dataset.drag);
    if (Math.abs(distance) < 3) return Number(price);
    const y = parseFloat(line.style.top) + distance;
    return y >= 0 && y < line.parentElement!.clientHeight - 24 ? priceAt(y) : 0;
  };
  return <div className={"chart-handle " + (tp ? "tp" : "sl")} data-price={price}>
    <button aria-label={(tp ? t("拖动止盈线", "Drag take profit") : t("拖动止损线", "Drag stop loss")) + " " + price}
      onPointerDown={e => {
        if (e.button !== 0 || !e.isPrimary) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        e.currentTarget.parentElement!.dataset.drag = String(e.clientY);
      }}
      onPointerMove={e => {
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
        const line = e.currentTarget.parentElement!;
        const next = atPointer(e);
        if (next > 0) {
          line.style.transform = "translateY(" + (e.clientY - Number(line.dataset.drag)) + "px)";
          setPreview(next);
        }
      }}
      onPointerCancel={cancel}
      onLostPointerCapture={cancel}
      onPointerUp={e => {
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
        // A rapid drag may end before React has painted the last move.
        const next = atPointer(e);
        cancel(e);
        if (next > 0) change(target, next);
      }}
      onClick={e => { if (!e.detail) change(target, Number(price)); }}>
      {tp ? "TP" : "SL"} {preview ?? price}
    </button>
  </div>;
}

export function Pane({ mode, candles, precision, lines, group, controls, annotations }: {
  mode: PaneMode; candles: Candle[]; precision: number; lines: StudyLine[]; group: ChartGroup;
  controls?: ChartControls; annotations?: OrderLine[];
}) {
  const t = useT();
  const element = useRef<HTMLDivElement>(null);
  const down = useRef<{ x: number; y: number; id: number }>();
  const instance = useRef<ReturnType<typeof makePane>>();
  const [time, setTime] = useState<Time>();
  const primary = mode === "candles" || mode === "area";
  useLayoutEffect(() => {
    const pane = makePane(element.current!, mode, precision, group, setTime);
    instance.current = pane;
    return () => { pane.destroy(); instance.current = undefined; };
  }, [mode, precision, group]);
  useLayoutEffect(() => {
    instance.current?.draw(candles, lines);
  }, [candles, lines, mode, group, precision]);
  useLayoutEffect(() => { instance.current?.interact(controls); });
  useLayoutEffect(() => instance.current?.annotate(annotations), [annotations, mode, precision, group]);
  const index = time === undefined ? candles.length - 1 : candles.findIndex(b => b.time === time);
  const selected = candles[index];
  const change = selected && Number(selected.open) > 0
    ? (Number(selected.close) / Number(selected.open) - 1) * 100 : undefined;
  const digits = digitsFor(mode, precision);
  return <div className={"chart-pane" + (primary ? " main-pane" : " sub-pane") + (controls?.pick ? " picking" : "")}>
    <div className="chart-target" ref={element} role="img"
      onPointerDown={e => {
        // v4 coalesces two quick clicks into a double click, dropping a distant
        // second anchor. Handle pointer taps and leave panning to the chart.
        down.current = controls?.pick && e.isPrimary && e.button === 0
          ? { id: e.pointerId, x: e.clientX, y: e.clientY } : undefined;
      }}
      onPointerCancel={() => { down.current = undefined; }}
      onPointerUp={e => {
        const start = down.current;
        down.current = undefined;
        if (!start || e.pointerId !== start.id || Math.hypot(e.clientX - start.x, e.clientY - start.y) > 5) return;
        const bounds = e.currentTarget.getBoundingClientRect();
        instance.current?.pick(e.clientX - bounds.left, e.clientY - bounds.top);
      }}
      aria-label={mode === "candles" ? t("K 线图", "Candlestick chart") : mode === "area" ? t("分时图", "Line chart") : mode} />
    {controls?.position && (["take_profit", "stop_loss"] as const).map(target => {
      const price = controls.position?.plan?.[target];
      return price && <DragHandle key={controls.position!.id + target + price} target={target} price={price}
        priceAt={y => instance.current?.priceAt(y) ?? 0} change={controls.change} />;
    })}
    <div className="legend" aria-hidden>
      {!primary && <b>{sublabels[mode]}</b>}
      {lines.map(series => <span key={series.label} style={{ color: series.color }}>
        {series.label} {fmt(atPoint(series, index, candles.length), digits)}</span>)}
      {primary && time !== undefined && !selected && <div className="ohlc">{t("该时刻无 K 线", "No candle at this time")}</div>}
      {primary && time !== undefined && selected &&
        <div className="ohlc">{utc(selected.time, true).slice(5, 16)} UTC
          {change !== undefined && <span className={tone(change)}>{signed(change, 3)}%</span>}
          <span>O {selected.open}</span><span>H {selected.high}</span>
          <span>L {selected.low}</span><span>C {selected.close}</span>
          <span>V {fmt(selected.volume, 4, true)}</span>
        </div>}
    </div>
  </div>;
}
