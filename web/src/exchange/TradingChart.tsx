import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  ColorType, CrosshairMode, LineStyle, createChart, type IChartApi, type ISeriesApi, type LogicalRange,
  type MouseEventParams, type Time, type UTCTimestamp,
} from "lightweight-charts";
import { IconMaximize, IconMinimize, IconRestore } from "@tabler/icons-react";
import { useT } from "./language";
import { fmt, utc } from "./format";
import { intervals, type Candle, type Detail, type Market } from "./types";
import { atPoint, calculate, cyan, studies, type Study, type StudyLine } from "./indicators";

type PaneMode = "candles" | "area" | "MACD" | "KDJ" | "RSI";
type Overlay = ISeriesApi<"Line"> | ISeriesApi<"Histogram">;
const up = "#0ecb81", down = "#f6465d";
const sublabels = { MACD: "MACD (12,26,9)", KDJ: "KDJ (9,3,3)", RSI: "RSI" };

/** All panes have one slot per bar (including warm-up whitespace). Pan or zoom from any pane. */
class ChartGroup {
  charts = new Set<IChartApi>();
  private syncing = false;
  private range: LogicalRange | null = null;

  connect(chart: IChartApi) {
    this.charts.add(chart);
    const scale = chart.timeScale();
    if (this.range) scale.setVisibleLogicalRange(this.range);
    const change = (range: LogicalRange | null) => {
      if (this.syncing || !range || !scale.width()) return;
      this.syncing = true;
      this.range = range;
      try {
        for (const other of this.charts) {
          if (other === chart) continue;
          const peer = other.timeScale();
          const previous = peer.getVisibleLogicalRange();
          if (previous && (Math.abs(previous.from - range.from) > 0.01 || Math.abs(previous.to - range.to) > 0.01))
            peer.setVisibleLogicalRange(range);
        }
      } finally { this.syncing = false; }
    };
    scale.subscribeVisibleLogicalRangeChange(change);
    return () => {
      scale.unsubscribeVisibleLogicalRangeChange(change);
      this.charts.delete(chart);
    };
  }

  reset() {
    for (const chart of this.charts) {
      chart.timeScale().resetTimeScale();
      chart.priceScale("right").applyOptions({ autoScale: true });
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
  const precision = mode === "KDJ" || mode === "RSI" ? 2 : mode === "MACD" ? scale + 1 : scale;
  const priceFormat = { type: "price" as const, precision, minMove: 10 ** -precision };
  const candle = mode === "candles" ? chart.addCandlestickSeries({
    upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false, priceFormat,
  }) : null;
  const area = mode === "area" ? chart.addAreaSeries({
    lineColor: cyan, lineWidth: 2, topColor: "#25b9d64a", bottomColor: "#25b9d600", priceFormat,
  }) : null;
  const overlays = new Map<string, Overlay>();
  let detach: (() => void) | undefined;
  const hover = (event: MouseEventParams) => onTime(event.time);
  chart.subscribeCrosshairMove(hover);

  function draw(data: Candle[], lines: StudyLine[]) {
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
    detach ??= group.connect(chart);
  }
  return { draw, destroy: () => {
    detach?.();
    chart.unsubscribeCrosshairMove(hover);
    chart.remove();
  } };
}

function Pane({ mode, candles, precision, lines, group }: {
  mode: PaneMode; candles: Candle[]; precision: number; lines: StudyLine[]; group: ChartGroup;
}) {
  const t = useT();
  const element = useRef<HTMLDivElement>(null);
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
  const index = time ? candles.findIndex(b => b.time === time) : candles.length - 1;
  const selected = candles[index] || candles[candles.length - 1];
  const digits = !primary && mode !== "MACD" ? 2 : precision + (mode === "MACD" ? 1 : 0);
  return <div className={"chart-pane" + (primary ? " main-pane" : " sub-pane")}>
    <div className="chart-target" ref={element} role="img"
      aria-label={mode === "candles" ? t("K 线图", "Candlestick chart") : mode === "area" ? t("分时图", "Line chart") : mode} />
    <div className="legend" aria-hidden>
      {!primary && <b>{sublabels[mode]}</b>}
      {lines.map(series => <span key={series.label} style={{ color: series.color }}>
        {series.label} {fmt(atPoint(series, index, candles.length), digits)}</span>)}
      {primary && time && selected &&
        <div className="ohlc">{utc(selected.time, true).slice(5, 16)} UTC
          <span>O {selected.open}</span><span>H {selected.high}</span>
          <span>L {selected.low}</span><span>C {selected.close}</span>
          <span>V {fmt(selected.volume, 4, true)}</span>
        </div>}
    </div>
  </div>;
}

export default function TradingChart({ detail, market, option = false }: { detail: Detail; market: Market; option?: boolean }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const [area, setArea] = useState(option);
  const [expanded, setExpanded] = useState(false);
  const [enabled, setEnabled] = useState<Study[]>(option ? [] : ["MA", "MACD", "KDJ"]);
  const group = useMemo(() => new ChartGroup(), [detail.timeframe, detail.symbol]);
  const data = useMemo(() => {
    const lines = new Map<Study, StudyLine[]>();
    for (const id of enabled) lines.set(id, calculate(id, detail.candles));
    return lines;
  }, [detail.candles, enabled]);
  const overlays = useMemo(() => [...(data.get("MA") ?? []), ...(data.get("BOLL") ?? [])], [data]);
  useLayoutEffect(() => {
    if (!expanded) return;
    const escape = (evt: KeyboardEvent) => { if (evt.key === "Escape") setExpanded(false); };
    document.addEventListener("keydown", escape);
    document.body.classList.add("chart-open");
    return () => {
      document.removeEventListener("keydown", escape);
      document.body.classList.remove("chart-open");
    };
  }, [expanded]);
  const common = { candles: detail.candles, precision: market.precision, group };
  return <div className={"charts" + (expanded ? " expanded" : "")}>
    <div className="chart-tools">
      {expanded && <strong>{market.base}/{market.quote}</strong>}
      <div>{intervals.map(tf => <button key={tf} aria-pressed={detail.timeframe === tf}
        onClick={() => { const next = new URLSearchParams(params); next.set("tf", tf); setParams(next, { replace: true }); }}>{tf}</button>)}</div>
      <div>
        <button aria-pressed={!area} onClick={() => setArea(false)}>{t("K线", "Candles")}</button>
        <button aria-pressed={area} onClick={() => setArea(true)}>{t("分时", "Line")}</button>
        <button className="icon-button reset-chart" title={t("还原缩放", "Reset zoom")} aria-label={t("还原缩放", "Reset zoom")}
          onClick={() => group.reset()}><IconRestore size={16} /></button>
        <button className="icon-button" aria-label={expanded ? t("退出全屏", "Exit full screen") : t("全屏", "Full screen")}
          onClick={() => setExpanded(!expanded)}>{expanded ? <IconMinimize size={16} /> : <IconMaximize size={16} />}</button>
      </div>
    </div>
    <Pane mode={area ? "area" : "candles"} lines={overlays} {...common} />
    <div className="indicator-tools">
      <span>{t("技术指标", "Indicators")}</span>
      {studies.map(id => <button key={id} aria-pressed={enabled.includes(id)}
        onClick={() => setEnabled(prev => prev.includes(id) ? prev.filter(n => n !== id) : [...prev, id])}>
        {id === "MA" ? t("均线 ", "") : id === "BOLL" ? t("布林带 ", "") : ""}{id}
      </button>)}
    </div>
    {(["MACD", "KDJ", "RSI"] as const).map(id => {
      const lines = data.get(id);
      return lines && <Pane key={id} mode={id} lines={lines} {...common} />;
    })}
  </div>;
}
