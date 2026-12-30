import { strategyFeed } from "./historyData";
import { useRef, useState } from "react";
import { hashKey, useQuery } from "@tanstack/react-query";
import { IconChartLine } from "@tabler/icons-react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { EquityCurve } from "./EquityCurve";
import { amount, fmt, signed, tone, utc } from "./format";
import { localError, useT } from "./language";
import { labels, type Grid } from "./strategyInputs";
import type { StrategySpec } from "./types";
import "./workshop.css";

type Request = StrategySpec & { grid: Grid };
type Row = {
  params: StrategySpec["params"]; equity: number[];
  stats: { return_pct: number; drawdown_pct: number; trades: number; fees: string; position: string };
};
type Comparison = {
  start: number; end: number; interval: number; initial: string;
  symbol: string; source: string; in_sample: true; rows: Row[];
};

export function useScan(owner: string, draft?: Request) {
  const [request, setRequest] = useState<Request>();
  const query = useQuery({
    queryKey: ["exchange", "scan", owner, request],
    queryFn: async ({ signal }) => (await api.post<Comparison>("/exchange/strategies/scan", request,
      { signal, timeout: 30000 })).data,
    enabled: !!request && !!draft, retry: false, refetchOnWindowFocus: false, staleTime: Infinity, gcTime: 0,
  });
  // Compare against the submitted draft so late responses cannot override edits.
  const changed = !!request && hashKey([request]) !== hashKey([draft]);
  return {
    query, request, changed,
    submit() {
      if (!draft || query.isFetching) return;
      if (changed || !request) setRequest(draft);
      else void query.refetch();
    },
  };
}

function Matrix({ data, grid, apply }: {
  data: Comparison; grid: Grid; apply: (params: StrategySpec["params"]) => void;
}) {
  const t = useT();
  const [sort, setSort] = useState("return_pct");
  const [selected, select] = useState(0);
  const chart = useRef<HTMLDivElement>(null);
  const axes = Object.keys(grid).filter(k => grid[k].length > 1);
  const rows = data.rows.map((row, index) => ({ ...row, index }));
  if (sort === "drawdown_pct") rows.sort((a, b) => a.stats.drawdown_pct - b.stats.drawdown_pct);
  if (sort === "trades") rows.sort((a, b) => b.stats.trades - a.stats.trades);
  const current = data.rows[selected] ?? data.rows[0];
  const names = axes.map(k => t(...labels[k])).join(" / ");
  const values = (row: Row) => axes.map(k => row.params[k]).join(" / ");
  const returnLabel = t("收益率", "Return"), drawdown = t("最大回撤", "Max drawdown"), trades = t("成交笔数", "Trades");
  return <>
    <div className="strategy-market">
      <strong>{data.symbol}</strong>
      <small>{strategyFeed(data.source, t)}</small>
      <select aria-label={t("排序依据", "Sort by")} value={sort} onChange={e => setSort(e.target.value)}>
        <option value="return_pct">{returnLabel} ↓</option>
        <option value="drawdown_pct">{drawdown} ↑</option>
        <option value="trades">{trades} ↓</option>
      </select>
    </div>
    <div ref={chart} className="strategy-equity">
      <div className="form-row"><b>{names} · {values(current)}</b>
        <span>{amount(data.initial)} → {fmt(current.equity[current.equity.length - 1], 4)} USDT</span></div>
      <EquityCurve values={current.equity} start={data.start} interval={data.interval} />
      <div className="form-row"><time>{utc(data.start, true).slice(0, 16)}</time>
        <time>{utc(data.end, true).slice(0, 16)} UTC</time></div>
      <div className="form-row">
        <span>{t("手续费", "Fee")} · {amount(current.stats.fees)} USDT</span>
        <span>{t("期末持仓", "Ending position")} · {amount(current.stats.position)}</span>
      </div>
    </div>
    <div className="scan-list">
      <div className="scan-columns scan-head" aria-hidden="true">
        <span>{names}</span><span>{returnLabel}</span><span>{drawdown}</span><span>{trades}</span>
      </div>
      {rows.map(row => <article className="scan-columns" key={row.index}>
        <button type="button" className="scan-chart" aria-pressed={row.index === selected}
          aria-label={t("查看权益曲线", "View equity curve") + " · " + names + " · " + values(row)} onClick={() => {
            select(row.index);
            chart.current?.scrollIntoView?.({ block: "nearest" });
          }}>
          <IconChartLine size={17} /><span><small>{names}</small>{values(row)}</span>
        </button>
        <span><small>{returnLabel}</small><b className={tone(row.stats.return_pct)}>{signed(row.stats.return_pct, 4)}%</b></span>
        <span><small>{drawdown}</small>{fmt(row.stats.drawdown_pct, 4)}%</span>
        <span><small>{trades}</small>{row.stats.trades}</span>
        <button className="outline" type="button" onClick={() => apply(row.params)}>{t("应用参数", "Apply")}</button>
      </article>)}
    </div>
  </>;
}

export function Workshop({ scan, apply }: {
  scan: ReturnType<typeof useScan>; apply: (params: StrategySpec["params"]) => void;
}) {
  const t = useT();
  const { query, request, changed } = scan;
  const code = isAxiosError(query.error) && query.error.response?.data?.error?.code;
  const failure = code === "feed_stale" ? t("尚未收齐这批回测所需的 K 线，请稍后重试。",
    "Some closed candles are missing. Try again later.")
    : code === "invalid_strategy" ? t("请检查每组买入数量。按最新收盘价计算，单次金额至少 1 USDT，含费支出不能超过预算。",
      "Check each buy size. At the latest close, each buy must be worth at least 1 USDT and fit the budget including fees.")
    : localError(query.error, t);
  return <>
    <p><b className="scan-badge">{t("样本内结果", "In-sample results")}</b> {t(
      "各组使用同一段已收盘行情，按收盘价成交并计入手续费，不计滑点。样本内排名不能预测未来收益。",
      "All runs use the same closed candles and include fees at closing prices without slippage. In-sample ranks do not predict future returns.")}</p>
    <p>{t("应用后将用最新收盘数据重新回测。启动策略需要单独确认。",
      "Apply to retest using the latest closed candles. Starting a strategy requires separate confirmation.")}</p>
    {changed ? <p role="status">{t("参数已更改，请重新扫描。", "Settings changed. Run the scan again.")}</p>
      : query.isFetching ? <p role="status">{t("扫描中…", "Scanning…")}</p>
      : query.isError ? <p role="alert" className="down">{failure}</p>
      : request && query.data && <Matrix key={query.dataUpdatedAt} data={query.data} grid={request.grid} apply={apply} />}
  </>;
}
