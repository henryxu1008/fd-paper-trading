import { useState } from "react";
import { Link } from "react-router-dom";
import { useTrial } from "./TrialProvider";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import {
  IconAlertTriangle, IconArrowRight, IconChevronLeft, IconChevronRight, IconCircleCheck,
  IconDatabase, IconDownload, IconRefresh, IconSearch,
} from "@tabler/icons-react";
import { api } from "../api/client";
import { downloadBlob } from "./CsvButton";
import { EntryDetail } from "./EntryDetail";
import { utc } from "./format";
import { localError, productLabel, sideLabel, useT } from "./language";
import { accountingPath, checkLabel, dailyCsv, difference, exact,
  type Book, type Check, type Closing, type Report } from "./accountingModel";
import type { Entry, Portfolio } from "./types";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";
import "./accounting.css";

type Section = "checks" | "issues" | "days" | "snapshot";
type Inspect = (sequence: number) => void;
const keyFor = (owner: string) => ["exchange", "portfolio", "accounting", owner];

function exportJson(data: Report | Closing, name: string) {
  downloadBlob(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }), name + ".json");
}

function Sequence({ n, inspect }: { n: number; inspect: Inspect }) {
  return <button className="ledger-event" onClick={() => inspect(n)}>#{n}<IconChevronRight size={14} /></button>;
}

function Trace({ owner, n, close }: { owner: string; n: number; close: () => void }) {
  const t = useT();
  const row = useQuery({
    queryKey: [...keyFor(owner), "entry", n],
    queryFn: async ({ signal }) => (await api.get<Entry>(accountingPath + "/entries/" + n, { signal })).data,
    gcTime: 0, retry: false, refetchOnWindowFocus: false,
  });
  if (row.isError) return <div className="acct-notice" role="alert">
    <span>#{n} · {(row.error as { response?: { status?: number } }).response?.status === 404
      ? t("找不到该笔流水。", "Ledger entry not found.") : localError(row.error, t)}</span>
    <button className="outline" onClick={close}>{t("关闭", "Close")}</button>
  </div>;
  if (!row.data) return <Loading />;
  return <EntryDetail entry={row.data} onClose={close} />;
}

function Checks({ rows, inspect }: { rows: Check[]; inspect: Inspect }) {
  const t = useT();
  return <Table columns={[
    t("核对项目", "Check"), t("流水重算", "Recomputed"), t("账面记录", "Recorded"),
    t("差额", "Difference"), t("状态", "Status"), t("相关流水", "Related entry"),
  ]} rows={rows.map((row, i) => ({
    key: i,
    cells: [
      <div>{checkLabel(row.code, t)}{row.key && <small className="acct-id">{row.key}</small>}</div>,
      exact(row.expected), exact(row.actual), <b className={row.ok ? "neutral" : "down"}>{difference(row)}</b>,
      row.ok ? <span className="up">{t("相符", "Matched")}</span> : <b className="down">{t("异常", "Mismatch")}</b>,
      row.sequence ? <Sequence n={row.sequence} inspect={inspect} /> : "—",
    ],
  }))} />;
}

const cash = ["available", "funding", "reserved", "net_flow"] as const;
const components = [...cash, "margin", "premium", "copy_cash"] as const;

function Snapshot({ book }: { book: Book }) {
  const t = useT();
  const symbol = t("交易对", "Market");
  const size = t("数量", "Size");
  return <div className="acct-snapshot">
    <p>{t("快照记录入账余额与持仓，不含浮动盈亏。冻结、保证金和权利金均以练习 USDT 计。",
      "Snapshots show ledger balances and positions, excluding unrealized P&L. Reserves, margin and premiums use practice USDT.")}</p>
    <dl>{components.map(code => <div key={code}><dt>{checkLabel(code, t)}</dt><dd>{exact(book[code])}</dd></div>)}</dl>
    {!!book.currencies.length && <>
      <h3>{t("币种余额", "Asset balances")}</h3>
      <Table columns={[t("币种", "Asset"), size]} rows={book.currencies.map(c => ({
        key: c.asset, cells: [c.asset, exact(c.amount)],
      }))} />
    </>}
    {!!book.holdings.length && <>
      <h3>{t("现货持仓", "Spot holdings")}</h3>
      <Table columns={[symbol, size, t("冻结数量", "Locked size"), checkLabel("cost_basis", t)]} rows={book.holdings.map(h => ({
        key: h.symbol, cells: [h.symbol, exact(h.quantity), exact(h.locked), exact(h.cost_basis)],
      }))} />
    </>}
    {(["orders", "positions"] as const).map(k => book[k].length > 0 && <div key={k}>
      <h3>{k === "orders" ? t("当前委托", "Open orders") : t("合约与期权持仓", "Perpetuals and options")}</h3>
      <Table columns={[symbol, t("交易产品", "Product"), t("方向", "Side"), size, t("占用金额", "Committed cash")]}
        rows={book[k].map(trade => ({
          key: trade.id,
          cells: [<div>{trade.symbol}<small className="acct-id">{trade.id}</small></div>,
            t(...productLabel[trade.product]), t(...sideLabel[trade.side]), exact(trade.quantity), exact(trade.collateral)],
        }))} />
    </div>)}
    {!!book.plans.length && <>
      <h3>{t("策略与跟单", "Strategies & copying")}</h3>
      <Table columns={[symbol, t("计划现金", "Plan cash"), size, checkLabel("copy_basis", t)]} rows={book.plans.map(p => ({
        key: p.id, cells: [<div>{p.symbol}<small className="acct-id">{p.id}</small></div>,
          exact(p.cash), exact(p.quantity), exact(p.cost_basis)],
      }))} />
    </>}
  </div>;
}

function Statements({ owner, report, inspect }: { owner: string; report: Report; inspect: Inspect }) {
  const t = useT();
  const [pages, setPages] = useState<string[]>([]);
  const [selected, setSelected] = useState<string>();
  const before = pages[pages.length - 1];
  const older = useQuery({
    queryKey: [...keyFor(owner), "days", before],
    enabled: !!before, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<{ days: Closing[] }>(accountingPath + "/days", {
      params: { before }, signal,
    })).data.days,
  });
  const days = before ? older.data : report.days;
  const day = days?.find(d => d.day === selected);
  if (day) return <>
    <div className="acct-caption">
      <button className="outline" onClick={() => setSelected(undefined)}>
        <IconChevronLeft size={15} />{t("返回日结", "Back to statements")}</button>
      <h2>{day.day} UTC · {day.closed ? t("日终快照", "Closing snapshot") : t("当日快照", "Intraday snapshot")}</h2>
      <button className="outline" onClick={() => exportJson(day, "statement-" + day.day)}>
        <IconDownload size={16} />{t("日结 JSON", "Statement JSON")}</button>
    </div>
    <Snapshot book={day.snapshot} />
  </>;
  return <>
    <div className="acct-caption">
      <p>{t("按 UTC 入账日汇总交易账户可用余额。只列有流水的日期，金额为练习 USDT。",
        "Trading cash by UTC posting date in practice USDT. Only days with entries are listed.")}</p>
      {!!days?.length && <button className="outline"
        onClick={() => downloadBlob(new Blob([dailyCsv(days)], { type: "text/csv;charset=utf-8" }),
          "statements-" + days[0].day + ".csv")}>
        <IconDownload size={16} />{t("本页 CSV", "Page CSV")}</button>}
    </div>
    {!report.ok && <p className="acct-notice gold">{t("有未解决的差异，仅显示已通过核对的日结记录。",
      "Discrepancies remain. Only previously reconciled statements are shown.")}</p>}
    {!days ? <Loading retry={older.isError ? () => void older.refetch() : undefined} /> :
      <Table columns={[
        t("入账日", "Posting day"), t("期初可用", "Opening"), t("净变动", "Change"), t("期末可用", "Closing"),
        t("手续费", "Fees"), t("净流入", "Net inflow"), t("流水笔数", "Entries"),
        t("首末流水", "First / last"), t("账户快照", "Snapshot"),
      ]} rows={days.map(d => ({
        key: d.day, cells: [
          <div>{d.day}<small className="acct-id">{d.closed ? t("已日结", "Closed") : t("未日结", "In progress")}</small></div>,
          exact(d.opening), exact(d.change), exact(d.closing), exact(d.fees), exact(d.flow), d.entries,
          <div><Sequence n={d.first_sequence} inspect={inspect} />
            {d.last_sequence !== d.first_sequence && <> – <Sequence n={d.last_sequence} inspect={inspect} /></>}</div>,
          <button className="text-action" onClick={() => setSelected(d.day)}>
            {t("查看快照", "View snapshot")}</button>,
        ],
      }))} />}
    {(before || days?.length === 31) && <div className="ledger-nav">
      {before && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
        <IconChevronLeft size={15} />{t("上一页", "Newer")}</button>}
      {days?.length === 31 && <button className="outline" onClick={() => setPages([...pages, days[days.length - 1].day])}>
        {t("下一页", "Older")}<IconChevronRight size={15} /></button>}
    </div>}
  </>;
}

function Results({ owner, report }: { owner: string; report: Report }) {
  const t = useT();
  const [active, select] = useState<Section>();
  const [trace, inspect] = useState<number>();
  const [input, setInput] = useState("");
  const tab = active ?? (report.ok ? "checks" : "issues");
  const tabs: Record<Section, string> = {
    checks: t("分项核对", "Checks"), issues: t("异常明细", "Issues"),
    days: t("每日结单", "Daily statements"), snapshot: t("账户快照", "Snapshot"),
  };
  const valid = /^[1-9]\d*$/.test(input) && Number.isSafeInteger(Number(input));
  return <>
    <section className="panel acct-status" aria-live="polite">
      <div className="acct-row">
        {report.ok && report.unverified_pnl ? <h2><IconAlertTriangle size={23} />
          {t("余额相符，历史盈亏未完全核实", "Balances match, historical P&L partly unverified")}</h2> : report.ok ? <h2 className="up"><IconCircleCheck size={23} />{t("账实相符", "Reconciled")}</h2> :
          <h2 className="down"><IconAlertTriangle size={23} />{t("发现差异", "Discrepancies")} · {report.issue_count}</h2>}
        <span>{report.source === "public" || report.source === "trial_quotes" ? t("公开行情", "Public quotes") : t("本机合成", "Synthetic")}
          {" · "}{utc(report.checked_at, true)} UTC · #{report.sequence}</span>
      </div>
      <dl>{cash.map(code => <div key={code}><dt>{checkLabel(code, t)} · USDT</dt><dd>{exact(report.snapshot[code])}</dd></div>)}</dl>
      {report.unverified_pnl != null && <div className="acct-row">
        <p>{t("缺少原始成交记录，首次出现于", "Missing fill records, starting at")}</p>
        <Sequence n={report.unverified_pnl} inspect={inspect} />
      </div>}
      {!report.ok && <div className="acct-row">
        <p>{t("请核查相关流水。重新对账不会改写资金或持仓。", "Review the linked entries. Rechecking leaves balances and positions unchanged.")}</p>
        {tab !== "issues" && <button className="outline" onClick={() => select("issues")}>{t("查看异常", "View issues")}</button>}
      </div>}
    </section>
    <section className="panel acct-report">
      <div className="acct-toolbar">
        <div className="category-tabs">{(Object.keys(tabs) as Section[]).map(k =>
          <button key={k} aria-pressed={tab === k} onClick={() => select(k)}>
            {tabs[k]}{k === "issues" && <span className={report.ok ? "neutral" : "down"}>{report.issue_count}</span>}
          </button>)}</div>
        <form onSubmit={e => { e.preventDefault(); if (valid) inspect(Number(input)); }}>
          <input inputMode="numeric" value={input} maxLength={16} placeholder={t("流水号", "Entry no.")}
            aria-label={t("流水号", "Entry no.")} onChange={e => setInput(e.target.value.trim())} />
          <button className="outline" disabled={!valid}><IconSearch size={15} />{t("查流水", "Find entry")}</button>
        </form>
      </div>
      {trace && <Trace owner={owner} n={trace} close={() => inspect(undefined)} />}
      {tab === "checks" && <>
        <p className="acct-caption">{t("差额为账面记录减去流水重算值。点击流水号查看原始事件。",
          "Difference = recorded − recomputed. Select an entry number for the original event.")}</p>
        <Checks rows={report.checks} inspect={inspect} />
      </>}
      {tab === "issues" && (report.issue_count > 0 ? <>
        <p className="acct-caption">{t("列出未通过的核对，最多显示 100 项。", "Up to 100 failed checks are shown.")}</p>
        <Checks rows={report.issues} inspect={inspect} />
      </> : <p className="empty">{t("未发现异常。", "No discrepancies found.")}</p>)}
      {tab === "snapshot" && <Snapshot book={report.snapshot} />}
      {tab === "days" && <Statements owner={owner} report={report} inspect={inspect} />}
    </section>
  </>;
}

function Center({ wallet }: { wallet: Portfolio }) {
  const trial = useTrial();
  const t = useT();
  const owner = wallet.user.id;
  const key = [...keyFor(owner), "report", wallet.sequence, Math.floor(wallet.time / 86400)];
  const cache = useQueryClient();
  const refresh = useSessionMutation({
    mutationFn: async () => (await api.post<Report>(accountingPath + "/reconcile", null, { timeout: 30000 })).data,
    retry: false, gcTime: 0,
    onSuccess: report => {
      if (cache.getQueryState(key)) cache.setQueryData<Report>(key, old => !old || report.sequence >= old.sequence ? report : old);
    },
  });
  const query = useQuery({
    queryKey: key,
    queryFn: async ({ signal }) => (await api.get<Report>(accountingPath, { signal, timeout: 30000 })).data,
    retry: false, refetchOnWindowFocus: false, gcTime: 0,
    refetchInterval: refresh.isPending ? false : 60000,
  });
  const data = query.data;
  return <div className="wallet accounting">
    <div className="page-top">
      <h1>{t("资金对账", "Reconciliation")}</h1>
      <div className="acct-actions">
        <Link className="outline" to="/wallet?tab=history">{t("资金流水", "Ledger")}<IconArrowRight size={15} /></Link>
        {data && <button className="outline" onClick={() => exportJson(data, "reconciliation-" + data.sequence)}>
          <IconDownload size={16} />{t("报告 JSON", "Report JSON")}</button>}
        <button className="primary" disabled={refresh.isPending || query.isFetching} onClick={() => refresh.mutate()}>
          <IconRefresh size={16} />{refresh.isPending ? t("正在核对…", "Checking…") : t("重新对账", "Reconcile now")}</button>
      </div>
    </div>
    {(query.isError || refresh.isError) && <p role="alert" className="acct-notice down">
      {localError(refresh.error ?? query.error, t)}
      {data && " " + t("下方仍是上次结果。", "The previous result is still displayed.")}</p>}
    {data ? <Results owner={owner} report={data} /> :
      <Loading retry={query.isError ? () => void query.refetch() : undefined} />}
    {trial === false && data && <details className="panel acct-recovery">
      <summary><IconDatabase size={17} />{t("本机备份与恢复", "Local backup and restore")}</summary>
      <p>{t("由本机管理员在项目目录运行。恢复命令默认在隔离环境演练，保留运行中的数据库。",
        "A local administrator runs these commands in the project directory. Restore uses an isolated rehearsal by default and preserves the running database.")}</p>
      <code>.\scripts\backup-paper-exchange.ps1{data.source === "public" && " -PublicQuotes"}</code>
      <code>.\scripts\restore-paper-exchange.ps1 -Backup "{t("备份文件路径", "backup file path")}"{data.source === "public" && " -PublicQuotes"}</code>
    </details>}
  </div>;
}

export default function Accounting() {
  return <Protected>{wallet => <Center key={wallet.user.id} wallet={wallet} />}</Protected>;
}
