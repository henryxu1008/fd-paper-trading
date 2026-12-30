import { useLayoutEffect, useRef, useState } from "react";
import { ColorType, createChart, CrosshairMode, type UTCTimestamp } from "lightweight-charts";
import { amount, fmt, utc } from "./format";
import { insightsText } from "./locales/insights";
import { errorCode, htmlLang, useLanguage, useT } from "./language";
import { dateLabel, net, TradeReport, useReport, type ReportParams } from "./TradeReport";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";

interface Totals {
  realized_pnl: string; fees: string | null; fills: number; closed: number; wins: number; losses: number;
}
interface Daily extends Totals { time: number; cumulative_pnl: string }
interface ReviewData {
  summary: Totals & { win_rate: string | null; max_drawdown: string };
  daily: Daily[]; reset_at: number; start: number; end: number;
}

function PerformanceChart({ rows }: { rows: Daily[] }) {
  const t = useT();
  const lang = useLanguage(s => s.lang);
  const node = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState<number>();
  const current = rows.find(row => row.time === hovered) ?? rows[rows.length - 1];
  useLayoutEffect(() => {
    if (!node.current) return;
    const chart = createChart(node.current, {
      autoSize: true, handleScale: false, handleScroll: false,
      localization: { locale: htmlLang(lang), priceFormatter: amount },
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#929dab" },
      grid: { vertLines: { visible: false }, horzLines: { color: "#2a3037" } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.08, bottom: 0.32 } },
      timeScale: { borderColor: "#2a3037", fixLeftEdge: true, fixRightEdge: true },
      crosshair: { mode: CrosshairMode.Normal, horzLine: { visible: false, labelVisible: false } },
    });
    const line = chart.addAreaSeries({
      lineColor: "#f0b90b", lineWidth: 2, topColor: "#f0b90b30", bottomColor: "#f0b90b00",
      priceLineVisible: false, lastValueVisible: false, pointMarkersVisible: rows.length < 8,
      priceFormat: { type: "price", precision: 8, minMove: 1e-8 },
    });
    const bars = chart.addHistogramSeries({ priceScaleId: "", priceLineVisible: false, lastValueVisible: false });
    bars.priceScale().applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    line.setData(rows.map(row => ({ time: row.time as UTCTimestamp, value: Number(row.cumulative_pnl) })));
    bars.setData(rows.map(row => ({
      time: row.time as UTCTimestamp, value: Number(row.realized_pnl),
      color: Number(row.realized_pnl) >= 0 ? "#0ecb81" : "#ff6073",
    })));
    chart.subscribeCrosshairMove(({ time }) => setHovered(typeof time === "number" ? time : undefined));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [lang, rows]);
  return <>
    <div className="review-legend">
      <time>{dateLabel(current.time)}</time>
      <span>{t("累计净损益", "Net P&L to date")} {net(current.cumulative_pnl)}</span>
      <span>{t("当日净损益", "Daily net P&L")} {net(current.realized_pnl)}</span>
    </div>
    <div className="review-chart" ref={node} role="img"
      aria-label={t("累计与每日已实现净损益", "Cumulative and daily net realized P&L")} />
  </>;
}

function DailyResults({ rows }: { rows: Daily[] }) {
  const t = useT();
  const [limit, setLimit] = useState(14);
  return <section className="panel activity daily-results">
    <h2>{t("每日表现", "Daily performance")} <small>UTC · USDT</small></h2>
    <Table columns={[
      t("日期", "Date"), t("成交笔数", "Fills"), t("结算笔数", "Exits"),
      t("盈利 / 亏损", "Wins / Losses"), t("手续费", "Fees"),
      t("当日净损益", "Daily net P&L"), t("累计净损益", "Cumulative net P&L"),
    ]} rows={rows.slice(-limit).reverse().map(row => ({
      key: row.time, cells: [
        dateLabel(row.time), row.fills, row.closed, row.wins + " / " + row.losses, amount(row.fees),
        net(row.realized_pnl), net(row.cumulative_pnl),
      ],
    }))} />
    {limit < rows.length && <div className="ledger-nav">
      <button className="outline" onClick={() => setLimit(limit + 14)}>{t("查看更多日期", "Show earlier days")}</button>
    </div>}
  </section>;
}

function Results({ wallet, params }: { wallet: Portfolio; params: ReportParams }) {
  const t = useT();
  const query = useReport<ReviewData>("review", wallet, params);
  if (errorCode(query.error) === "evidence_gap") return <p className="empty down" role="alert">{insightsText(t)("evidence_gap")}</p>;
  if (!query.data) return <Loading retry={query.isError ? () => void query.refetch() : undefined} />;
  const { summary: s, daily, reset_at, start, end } = query.data;
  return <>
    <section className="panel review-summary">
      {s.fees == null && <p className="gold">{insightsText(t)("fee_gap")}</p>}
      <dl>
        <div><dt>{t("已实现净损益", "Net realized P&L")} · USDT</dt><dd>{net(s.realized_pnl)}</dd></div>
        <div><dt>{t("成交笔数", "Fills")}</dt><dd>{s.fills}</dd></div>
        <div><dt>{t("手续费", "Fees")} · USDT</dt><dd>{amount(s.fees)}</dd></div>
        <div><dt>{t("胜率", "Win rate")}</dt>
          <dd>{s.win_rate == null ? "—" : fmt(s.win_rate) + "%"} <small>{s.wins} / {s.closed}</small></dd></div>
        <div><dt>{t("最大回撤", "Max drawdown")}</dt><dd>{amount(s.max_drawdown)}%</dd></div>
      </dl>
      {daily.length > 0 && s.fills > 0 ? <PerformanceChart rows={daily} /> :
        <p className="empty">{t("所选区间暂无成交。", "No fills in this period.")}</p>}
      <div className="review-window">
        {start < end && <span>{dateLabel(start)} – {dateLabel(end - 1)} UTC</span>}
        {reset_at > 0 && <span>{t("最近重置", "Last reset")} · {utc(reset_at, true)} UTC</span>}
      </div>
      <details>
        <summary>{t("统计说明", "How metrics are calculated")}</summary>
        <p>{t("净损益按结算日统计，不含浮动损益和充提。手续费按发生日列示，无需从净损益中再次扣除。",
          "Net P&L is recognized on exit and excludes open P&L and transfers. Fees are shown on the day charged. Do not subtract them again.")}</p>
        <p>{t("胜率为盈利笔数除以结算笔数。部分平仓和到期结算均按笔计。",
          "Win rate is profitable exits divided by all exits. Each partial close and expiry counts separately.")}</p>
        <p>{t("最大回撤以账户初始练习金加区间累计净损益为基准，按日计算从峰值到后续低点的最大跌幅。",
          "Max drawdown measures the largest daily peak-to-trough decline on your starting balance plus cumulative net P&L in this period.")}</p>
      </details>
    </section>
    <DailyResults rows={s.fills ? daily : []} />
  </>;
}

export default function Review() {
  return <Protected>{wallet => <TradeReport report="review" wallet={wallet}>
    {params => <Results wallet={wallet} params={params} />}
  </TradeReport>}</Protected>;
}
