import { useEffect, useRef } from "react";
import { ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import type { LocalMarketBar } from "../api/paperMarkets";

export default function PaperMarketCandles({ bars, label }: { bars: LocalMarketBar[]; label: string }) {
  const container = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = container.current;
    if (!el) return;
    const chart = createChart(el, {
      width: el.clientWidth,
      height: el.clientHeight,
      layout: { background: { type: ColorType.Solid, color: "#171a21" }, textColor: "#e6e8eb" },
      grid: { vertLines: { color: "#242b37" }, horzLines: { color: "#242b37" } },
      timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#2a2f3a" },
      rightPriceScale: { borderColor: "#2a2f3a" },
    });
    const data = bars.map(b => ({
      time: b.ts as UTCTimestamp, open: Number(b.open), high: Number(b.high),
      low: Number(b.low), close: Number(b.close),
    })).filter(b => Number.isSafeInteger(b.time) && b.time > 0 &&
      [b.open, b.high, b.low, b.close].every(v => Number.isFinite(v) && v > 0));
    // Plot coordinates alone are numeric. Quote text and OHLC labels retain the server decimals.
    data.sort((a, b) => a.time - b.time);
    const increasing = data.filter((b, i) => i === 0 || data[i - 1].time < b.time);
    const series = chart.addCandlestickSeries({ upColor: "#46cd9a", downColor: "#ed807c", borderVisible: false });
    series.setData(increasing);
    chart.timeScale().fitContent();
    const resize = new ResizeObserver(() => {
      chart.resize(el.clientWidth, el.clientHeight);
    });
    resize.observe(el);
    return () => {
      resize.disconnect();
      chart.remove();
    };
  }, [bars]);
  return <div className="mc-chart" ref={container} role="img" aria-label={label} />;
}
