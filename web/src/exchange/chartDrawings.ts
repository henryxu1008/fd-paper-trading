import { LineStyle, type IChartApi, type ISeriesApi, type UTCTimestamp } from "lightweight-charts";
import { fibonacciretracement } from "technicalindicators";
import type { Candle, OpenTrade } from "./types";

export type Point = { time: number; price: number };
export type Drawing = { kind: "level"; start: Point } | { kind: "trend" | "fib"; start: Point; end: Point };
export type Target = "take_profit" | "stop_loss";
export type ChartControls = {
  drawings: Drawing[];
  start?: Point;
  pick?: (point: Point) => void;
  position?: OpenTrade;
  change: (target: Target, price: number) => void;
};
export const maxDrawings = 20;

function point(item?: Point) {
  return item && Number.isSafeInteger(item.time) && item.time > 0 &&
    Number.isFinite(item.price) && item.price > 0;
}

export function readDrawings(key: string): Drawing[] {
  try {
    const items = JSON.parse(localStorage.getItem(key) ?? "[]");
    if (Array.isArray(items)) return items.filter((d: Drawing) =>
      point(d?.start) && (d.kind === "level" || ((d.kind === "trend" || d.kind === "fib") && point(d.end)))
    ).slice(-maxDrawings);
  } catch { /* Unavailable storage, or an older/invalid sketchbook. */ }
  return [];
}

type PriceSeries = ISeriesApi<"Candlestick"> | ISeriesApi<"Area">;

// Native lines follow price and time scales through pan, zoom and resize. A trend must
// not introduce extra timestamps into the shared time axis as old bars roll off.
export function renderDrawings(chart: IChartApi, series: PriceSeries, bars: Candle[], drawings: Drawing[], start?: Point) {
  const dispose: (() => void)[] = [];
  const level = (price: number, color: string, title = "") => {
    const line = series.createPriceLine({ price, title, color, lineWidth: 1,
      lineStyle: title ? LineStyle.Dashed : LineStyle.Solid, axisLabelVisible: true });
    dispose.push(() => series.removePriceLine(line));
  };
  if (start) level(start.price, "#f0b90b", "①");
  for (const item of drawings) {
    if (item.kind === "level") {
      level(item.start.price, "#25b9d6");
    } else if (item.kind === "fib") {
      const retracement = fibonacciretracement(item.start.price, item.end.price);
      [0, 23.6, 38.2, 50, 61.8, 78.6, 100].forEach((pct, index) =>
        level(retracement[index], index === 3 ? "#f0b90b" : "#c585ff", pct + "%"));
    } else if (item.start.time !== item.end.time) {
      const ends = [item.start, item.end].sort((a, b) => a.time - b.time);
      // A mobile chart can be hidden at mount. Its time scale has no pixel
      // coordinates yet, but the timestamps are already available.
      if (ends.some(p => !bars.some(bar => bar.time === p.time))) continue;
      const trend = chart.addLineSeries({
        color: "#25b9d6", lineWidth: 2, pointMarkersVisible: true, pointMarkersRadius: 3,
        crosshairMarkerVisible: false, lastValueVisible: false, priceLineVisible: false,
        autoscaleInfoProvider: () => null,
      });
      trend.setData(ends.map(p => ({ time: p.time as UTCTimestamp, value: p.price })));
      dispose.push(() => chart.removeSeries(trend));
    }
  }
  return () => dispose.forEach(remove => remove());
}
