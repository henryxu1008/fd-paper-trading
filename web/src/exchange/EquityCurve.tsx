import { useLayoutEffect, useRef } from "react";
import { ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { useT } from "./language";
import { fmt } from "./format";

export function EquityCurve({ values, start, interval, times, label }: {
  values: number[]; start: number; interval: number; times?: number[]; label?: string;
}) {
  const change = values[values.length - 1] - values[0];
  const equity = values;
  const ref = useRef<HTMLDivElement>(null);
  const t = useT();
  useLayoutEffect(() => {
    if (!ref.current) return;
    const node = ref.current;
    const chart = createChart(node, {
      width: node.clientWidth, height: node.clientHeight, autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { visible: false } },
      rightPriceScale: { visible: false, scaleMargins: { top: 0.09, bottom: 0.08 } },
      timeScale: { visible: false, fixLeftEdge: true, fixRightEdge: true },
      crosshair: { horzLine: { visible: false }, vertLine: { visible: false } },
      handleScroll: false, handleScale: false,
    });
    const color = change >= 0 ? "#0ecb81" : "#ff6073";
    const area = chart.addAreaSeries({
      lineColor: color, lineWidth: 2, topColor: color + "42", bottomColor: color + "04",
      priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
    });
    area.setData(equity.map((value, i) => ({ time: (times?.[i] ?? start + i * interval) as UTCTimestamp, value })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [equity, start, interval, change, times]);
  return <div className="demo-curve" ref={ref} role="img" aria-label={
    (label ?? t("模拟权益曲线", "Practice equity")) + " " + fmt(equity[0]) + " → " + fmt(equity[equity.length - 1]) + " USDT"
  } />;
}
