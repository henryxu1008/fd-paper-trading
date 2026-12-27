import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { amount, fmt, signed, tone, utc } from "./format";
import { errorCode, localError, useT, type Translate } from "./language";
import { labels } from "./strategyInputs";
import type { Deviation, Report, Selection } from "./researchModel";
import { memberName } from "./ResearchValidation";
import { Loading } from "./ui";
import { Table } from "./Wallet";

const timestamp = (ts: number) => utc(ts, true).slice(0, 16);
const sideLabel = (side: string, t: Translate) => side === "BUY" ? t("买入", "Buy") : t("卖出", "Sell");
const params = (fields: Record<string, number>, t: Translate) =>
  Object.entries(fields).map(([k, value]) => t(...labels[k]) + " " + amount(value)).join(" · ");

function windowOutcome(t: Translate, total: number, daily?: number, trades?: number) {
  return <div>
    <span className={tone(total)}>{signed(total)}%</span>
    {daily != null && <small className="research-sample">{t("日均收益", "Daily average")} {signed(daily, 4)}%</small>}
    {trades != null && <small className="research-sample">{t("成交笔数", "Trades")} {trades}</small>}
  </div>;
}

export function Optimization({ selection }: { selection: Selection }) {
  const t = useT();
  const { windows, ranking } = selection;
  const drawdown = t("最大回撤", "Max drawdown"), settings = t("策略参数", "Parameters");
  return <>
    {!!windows.length && <>
      <h2>{windows.length === 1 ? t("单次样本外", "Holdout") : t("滚动验证", "Walk-forward tests")} · UTC</h2>
      <Table columns={[t("训练期", "Training"), t("验证期", "Test"), settings,
        t("训练收益", "Train return"), t("验证收益", "Test return"), drawdown]}
        rows={windows.map(w => ({ key: w.test_start, cells: [
          <>{timestamp(w.train_start)}<br />{timestamp(w.train_end)}</>,
          <>{timestamp(w.test_start)}<br />{timestamp(w.test_end)}</>,
          <span className="research-params">{params(w.params, t)}</span>,
          windowOutcome(t, w.train_return_pct, w.train_daily_pct, w.train_trade_count),
          windowOutcome(t, w.return_pct, w.test_daily_pct, w.trade_count),
          fmt(w.drawdown_pct) + "%",
        ] }))} />
    </>}
    <h2>{windows.length ? t("最后训练窗口排名", "Final training window ranking") : t("样本内排名", "In-sample ranking")}</h2>
    <Table columns={[settings, t("收益率", "Return"), drawdown, t("夏普比率", "Sharpe"), t("成交笔数", "Trades")]}
      rows={ranking.map((r, i) => ({ key: i, cells: [
        <span className="research-params">{params(r.params, t)}</span>,
        <span className={tone(r.return_pct)}>{signed(r.return_pct)}%</span>, fmt(r.drawdown_pct) + "%",
        fmt(r.sharpe), r.trade_count,
      ] }))} />
  </>;
}

function Paged<T>({ columns, entries, cells }: { columns: string[]; entries: T[]; cells: (entry: T) => ReactNode[] }) {
  const t = useT();
  const [page, setPage] = useState(0);
  const size = 20, pages = Math.ceil(entries.length / size);
  const offset = page * size;
  return <>
    <Table columns={columns} rows={entries.slice(offset, offset + size).map((entry, i) =>
      ({ key: offset + i, cells: cells(entry) }))} />
    {pages > 1 && <div className="ledger-nav">
      <small>{page + 1} / {pages}</small>
      <button className="outline" disabled={!page} onClick={() => setPage(page - 1)}>{t("上一页", "Previous")}</button>
      <button className="outline" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>{t("下一页", "Next")}</button>
    </div>}
  </>;
}

export function TradeHistory({ report }: { report: Report }) {
  const t = useT();
  const members = report.result.members;
  const basket = members && members.length > 1;
  return <>
    <p>{t("时间为 K 线起始时刻。信号在该根收盘后生效。", "Times mark bar opens. A signal is available only after its bar closes.")}</p>
    <Paged entries={report.result.trades} columns={[
      ...(basket ? [t("策略", "Strategy")] : []),
      t("交易对", "Pair"), t("方向", "Side"), t("信号", "Signal") + " · UTC", t("成交", "Fill") + " · UTC",
      t("成交量 / 委托量", "Filled / requested"), t("成交价格", "Fill price"), t("手续费", "Fee"),
      t("滑点", "Slippage"), t("已实现盈亏", "Realized P&L"),
    ]} cells={row => [
      ...(basket ? [row.member != null && members[row.member] ? memberName(members[row.member], row.member, t) : "—"] : []),
      row.symbol, sideLabel(row.side, t), timestamp(row.signal_ts), timestamp(row.ts),
      amount(row.quantity) + " / " + amount(row.requested), amount(row.price), amount(row.fee), amount(row.slippage),
      row.side === "SELL" ? amount(row.realized) : "—"]} />
  </>;
}

export function DeviationTable({ id, owner }: { id: string; owner: string }) {
  const t = useT();
  const query = useQuery({
    queryKey: ["exchange", "portfolio", "research", owner, id, "deviation"],
    queryFn: async ({ signal }) =>
      (await api.get<Deviation>("/exchange/research/" + id + "/deviation", { signal, timeout: 30000 })).data,
    refetchOnWindowFocus: false, gcTime: 0, retry: false,
  });
  if (query.isError) return <div>
    <p className="gold" role="alert">{errorCode(query.error) === "feed_stale"
      ? t("无法核对原始行情版本，已停止计算成交偏差。", "The original data version could not be verified. Fill deviation is unavailable.")
      : localError(query.error, t)}</p>
    <button className="outline" onClick={() => void query.refetch()}>{t("重试", "Retry")}</button>
  </div>;
  const data = query.isPaused ? undefined : query.data;
  return <>
    <p>{t("对比本账户在报告区间内这些交易对的模拟成交价与对应 K 线开盘价，包含手动成交。正数表示成交不利。",
      "Compares this account’s paper fills for these markets and dates with the corresponding bar opens. Includes manual fills. Positive means worse execution.")}</p>
    {data ? <>
      <dl className="strategy-stats">
        <div><dt>{t("匹配 / 成交", "Matched / fills")}</dt><dd>{data.matched} / {data.fills}</dd></div>
        <div><dt>{t("平均偏差", "Mean deviation")} · bp</dt><dd>{fmt(data.mean_bps)}</dd></div>
      </dl>
      {data.fills > data.rows.length && <p>{t("仅列出最近 200 笔，均值按全部匹配记录计算。", "Showing the latest 200 fills. The mean includes all matched fills.")}</p>}
      <Paged entries={data.rows} columns={[
        t("交易对", "Pair"), t("方向", "Side"), "UTC", t("成交价格", "Fill price"),
        t("参考开盘价", "Reference open"), t("成交偏差", "Fill deviation") + " · bp",
      ]} cells={r => [r.symbol, sideLabel(r.side, t), utc(r.time, true), amount(r.price), amount(r.expected),
        r.bps === null ? "—" : signed(r.bps)]} />
    </> : <Loading retry={query.isPaused ? () => void query.refetch() : undefined} />}
  </>;
}
