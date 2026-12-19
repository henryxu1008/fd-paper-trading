import { useLayoutEffect, useRef, useState } from "react";
import { ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { CsvButton } from "./CsvButton";
import { amount, utc } from "./format";
import { useT } from "./language";
import { Table } from "./Wallet";

type Stats = { registrations: number; traders: number; fills: number; fees: string; participants: number };
export type AnalyticsReport = { days: number; as_of: number; start: number; totals: Stats; daily: (Stats & { day: number })[] };
const metrics = ["registrations", "traders", "fills", "fees", "participants"] as const;

function DailyChart({ daily, metric, label }: { daily: AnalyticsReport["daily"]; metric: keyof Stats; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, {
      autoSize: true, height: 190, width: ref.current.clientWidth,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#929dab" },
      grid: { vertLines: { visible: false }, horzLines: { color: "#2a3037" } },
      timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.1, bottom: 0 } },
      handleScroll: false, handleScale: false,
    });
    const series = chart.addHistogramSeries({
      color: "#00b9b1", priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "price", precision: metric === "fees" ? 6 : 0, minMove: metric === "fees" ? 0.000001 : 1 },
    });
    series.setData([...daily].sort((a, b) => a.day - b.day).map(row => ({
      time: row.day as UTCTimestamp, value: Number(row[metric]),
    })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [daily, metric]);
  return <div className="gov-chart" ref={ref} role="img" aria-label={label} />;
}

export function Analytics({ data, changeDays, canExport }: {
  data: AnalyticsReport; changeDays: (days: number) => void; canExport: boolean;
}) {
  const t = useT();
  const [metric, setMetric] = useState<keyof Stats>(data.totals.fills ? "fills" : "registrations");
  const labels = {
    registrations: t("新注册账户", "New accounts"), traders: t("成交账户", "Trading accounts"),
    fills: t("成交次数", "Fills"), fees: t("模拟手续费", "Practice fees") + " · USDT",
    participants: t("活动报名账户", "Event entrants"),
  };
  return <section className="gov-analytics">
    <div className="gov-tools">
      <p>{utc(data.start, true).slice(0, 10)} – {utc(data.as_of, true)} UTC</p>
      <select aria-label={t("统计窗口", "Performance window")} value={data.days} onChange={e => changeDays(Number(e.target.value))}>
        {[7, 30, 90].map(days => <option key={days} value={days}>{days} {t("天", "days")}</option>)}
      </select>
      {canExport && <CsvButton report="admin/analytics" params={{ days: data.days }} name="analytics" />}
    </div>
    <div className="gov-metrics">{metrics.map(key => <button key={key} aria-pressed={metric === key} onClick={() => setMetric(key)}>
      <span>{labels[key]}</span><b>{amount(data.totals[key])}</b>
    </button>)}</div>
    {data.daily.some(row => Number(row[metric])) ? <DailyChart daily={data.daily} metric={metric} label={labels[metric]} />
      : <p className="empty">{t("暂无记录", "No records yet")}</p>}
    <p>{t("选择指标查看每日变化。成交和报名账户在各自统计时段内去重，今日数据尚未完整。",
      "Select a metric for its daily trend. Trading accounts and entrants count once per period. Today is partial.")}</p>
    <Table columns={[t("日期", "Date") + " · UTC", ...metrics.map(key => labels[key])]}
      rows={[...data.daily].sort((a, b) => b.day - a.day).map(row => ({
        key: row.day, cells: [utc(row.day, true).slice(0, 10), ...metrics.map(key => amount(row[key]))],
      }))} />
  </section>;
}
