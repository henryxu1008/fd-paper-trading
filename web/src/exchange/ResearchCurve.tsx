import { useLayoutEffect, useRef, useState } from "react";
import { ColorType, createChart, LineStyle, type UTCTimestamp } from "lightweight-charts";
import { fmt, utc } from "./format";
import { useT } from "./language";
import type { Point } from "./researchModel";

export function ResearchCurve({ points }: { points: Point[] }) {
  const t = useT();
  const [drawdown, setDrawdown] = useState(false);
  const [cursor, setCursor] = useState<Point>();
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = ref.current!;
    const chart = createChart(node, {
      autoSize: true, width: node.clientWidth, height: node.clientHeight,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#929dab", attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: "#1e2428" } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, minBarSpacing: 0.01 },
      handleScroll: false, handleScale: false,
    });
    const color = drawdown ? "#ff6073" : "#00b9b1";
    const area = chart.addAreaSeries({
      lineWidth: 2, lineColor: color, topColor: color + "36", bottomColor: color + "02",
      priceLineVisible: false, lastValueVisible: false,
      priceFormat: drawdown ? { type: "percent" } : { type: "price" },
    });
    area.setData(points.map(p => ({ time: p.ts as UTCTimestamp, value: drawdown ? -p.drawdown_pct : p.equity })));
    if (!drawdown) {
      const hold = chart.addLineSeries({
        color: "#f0b90b", lineWidth: 1, lineStyle: LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false,
      });
      hold.setData(points.map(p => ({ time: p.ts as UTCTimestamp, value: p.benchmark })));
    }
    const byTime = new Map(points.map(p => [p.ts, p]));
    chart.subscribeCrosshairMove(e => setCursor(byTime.get(Number(e.time))));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [drawdown, points]);
  const point = cursor ?? points[points.length - 1];
  const equity = t("组合权益", "Equity"), benchmark = t("等权持有", "Equal-weight hold"), risk = t("回撤", "Drawdown");
  return <div className="strategy-equity">
    <div className="strategy-market">
      <div className="research-options">
        <button aria-pressed={!drawdown} onClick={() => setDrawdown(false)}>{equity} · USDT</button>
        <button aria-pressed={drawdown} onClick={() => setDrawdown(true)}>{risk} · %</button>
      </div>
      <small>{utc(point.ts, true).slice(0, 16)} UTC</small>
    </div>
    <div className="research-key">
      {drawdown ? <b className="down">{risk} {fmt(point.drawdown_pct)}%</b> :
        <><span>{equity} {fmt(point.equity)}</span><span>{benchmark} {fmt(point.benchmark)}</span></>}
    </div>
    <div ref={ref} className="research-chart" role="img" aria-label={drawdown ? risk : equity + " / " + benchmark} />
    <p>{t("时间标记 K 线开盘，权益按收盘计算。等权持有基准不计费用。", "Times mark bar opens. Equity uses closing prices. The equal-weight benchmark excludes costs.")}</p>
  </div>;
}
