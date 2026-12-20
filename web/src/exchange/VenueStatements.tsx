import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconTicket } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { EquityCurve } from "./EquityCurve";
import { time } from "./VenueOverview";
import { endpoint, venueError, type Account } from "./venueModel";
import { Table } from "./Wallet";
import { Loading } from "./ui";
import { useT, sideLabel } from "./language";
import { liveLabel, liveText } from "./locales/venues";

type Point = { at: number; usdt: string; unpriced: string[] };
type Day = { day: number; date: string; through: number; closing: Point; blocked: boolean; ticket_id: number | null };
const columns = ["opening", "trade", "pnl", "funding", "external", "fee", "expected", "closing", "difference"] as const;
type Amounts = Record<"asset" | typeof columns[number], string>;
type Receipt = {
  id: string; kind: "fill" | "liquidation" | "funding" | "transfer" | "deposit" | "withdrawal"; at: number;
  millisecond?: number;
  symbol?: string; product?: "spot" | "swap"; side?: "BUY" | "SELL"; order_id?: string; quantity?: string;
  price?: string; payment?: string; currency?: string; incomplete?: boolean;
  legs: { asset: string; amount: string; role: "trade" | "pnl" | "funding" | "external" | "fee" }[];
};
type Statement = Day & { opened_at: number; points: Point[]; count: number; reference: string; issues: string[];
  lines: Amounts[]; entries: Receipt[]; offset: number;
  gaps: { asset: string; at: number; observed_from?: number; observed: string; expected: string; difference: string }[] };
type Page = { owner_id: string; account: string; days: Day[]; more: boolean; unresolved: Day | null; statement: Statement | null };

function Curve({ days, item }: { days: Day[]; item: Statement }) {
  const t = useT(), w = liveText(t);
  const [daily, setDaily] = useState(false);
  const { values, times, unpriced } = useMemo(() => {
    const observations = daily ? days.map(d => d.closing).reverse() : item.points;
    const points = new Map(observations.map(p => [p.at, Number(p.usdt)]));
    return { times: [...points.keys()], values: [...points.values()], unpriced: [...new Set(observations.flatMap(p => p.unpriced))] };
  }, [days, daily, item.points]);
  return <section className="panel statement-curve">
    <div className="live-line">
      <h2>{w("curve")} <span>USDT</span></h2>
      <div className="live-tabs">{(["intraday", "closes"] as const).map(mode =>
        <button key={mode} aria-pressed={daily === (mode === "closes")} onClick={() => setDaily(mode === "closes")}>
          {w(mode)}</button>)}</div>
    </div>
    {values.length > 1 ? <>
      <EquityCurve values={values} times={times} interval={0} start={0} label={w("curve")} />
      <div className="live-line"><span>{time(times[0])}</span><span>{time(times[times.length - 1])} UTC</span></div>
    </> : <p>{w("fewPoints")}</p>}
    {unpriced.length > 0 && <p className="gold">{w("unpriced")} · {unpriced.join(", ")}</p>}
  </section>;
}

function Issue({ item, disabled, refresh, path }: {
  item: Statement; disabled: boolean; refresh: () => void; path: string;
}) {
  const t = useT(), w = liveText(t);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [ticket, setTicket] = useState<number>();
  const id = item.ticket_id ?? ticket;
  async function open() {
    const token = useAuth.getState().token;
    setBusy(true);
    setError("");
    try {
      const res = await api.post<{ ticket_id: number }>(path + "/" + item.reference + "/ticket", {});
      if (token !== useAuth.getState().token) return;
      setTicket(res.data.ticket_id);
      refresh();
    } catch (err) {
      setError(venueError(err, t));
    } finally { setBusy(false); }
  }
  if (!item.blocked && !id) return null;
  return <div className="statement-issue">
    <div>
      {item.issues.map(issue => <p key={issue} className="gold">{liveLabel(issue, t)}</p>)}
      {item.gaps?.map((gap, i) => <p key={i}>
        {gap.observed_from != null && time(gap.observed_from) + " – "}{time(gap.at)} UTC · {gap.asset} · {gap.expected} → {gap.observed}
        {" · "}{w("difference")} <b className="down">{gap.difference}</b></p>)}
      {item.blocked && <p>{w("ticketHint")}</p>}
      {error && <p role="alert" className="down">{error}</p>}
    </div>
    {id ? <Link className="outline" to={"/support?ticket=" + id}>{w("viewCase")} #{id}<IconArrowUpRight size={16} /></Link>
      : <button className="outline" disabled={disabled || busy} onClick={() => void open()}>
        <IconTicket size={17} />{w("openCase")}</button>}
  </div>;
}

function Receipts({ account, item, page }: { account: string; item: Statement; page: (offset: number) => void }) {
  const t = useT(), w = liveText(t);
  return <section className="panel">
    <div className="live-line"><h2>{w("receipts")} <span>{item.count}</span></h2>
      <Link className="outline" to={"/order-center?environment=live&account=" + encodeURIComponent(account)}>
        {t("统一订单", "Unified orders")}<IconArrowUpRight size={16} /></Link>
    </div>
    <Table columns={[t("时间 (UTC)", "Time (UTC)"), w("reference"), w("instrument"), w("order"), w("posting")]}
      rows={item.entries.map(e => ({
        key: [e.kind, e.product, e.symbol, e.id].join("/"),
        cells: [time(e.at) + (e.millisecond == null ? "" : "." + String(e.millisecond).padStart(3, "0")),
          <div>{w(e.kind === "liquidation" ? "liquidationEvent" : e.kind)}<br /><code>{e.id}</code></div>,
          e.symbol && e.product ? <div>{e.symbol} · {w(e.product)}
            {e.side && <div>{t(...sideLabel[e.side])} {e.quantity} × {e.price}</div>}</div> : "—",
          e.order_id && e.symbol ? <Link className="gold" to={"/order-center?" + new URLSearchParams({
            environment: "live", account, symbol: e.symbol, q: e.order_id,
          })}>#{e.order_id}<IconArrowUpRight size={14} /></Link> : "—",
          <div>{e.legs.map((leg, index) => <div key={index}>{w(leg.role)} · <b>{leg.amount} {leg.asset}</b></div>)}
            {e.payment && <div>{w("payment")} · {e.payment} {e.currency}</div>}
            {e.incomplete && <span className="down">{w("missing_receipt")}</span>}</div>],
      }))} />
    {item.count > 50 && <div className="live-buttons">
      <button className="outline" disabled={!item.offset} onClick={() => page(Math.max(item.offset - 50, 0))}>
        {t("上一页", "Newer")}</button>
      <span>{item.offset + 1}–{item.offset + item.entries.length} / {item.count}</span>
      <button className="outline" disabled={item.offset + 50 >= item.count} onClick={() => page(item.offset + 50)}>
        {t("下一页", "Older")}</button>
    </div>}
  </section>;
}

export function VenueStatements({ owner, account, disabled, updated }: {
  owner: string; account: Account; disabled: boolean; updated: number;
}) {
  const t = useT(), w = liveText(t);
  const [selected, setSelected] = useState<{ day?: number; before?: number; offset: number }>({ offset: 0 });
  const path = endpoint + "/" + encodeURIComponent(account.id) + "/statements";
  const query = useQuery({
    queryKey: ["exchange", "portfolio", "statements", owner, account.id, selected],
    queryFn: async ({ signal }) => (await api.get<Page>(path, { params: selected, signal })).data,
    retry: false, gcTime: 0,
  });
  const previous = useRef(updated);
  const refresh = query.refetch;
  useEffect(() => {
    if (previous.current !== updated) void refresh();
    previous.current = updated;
  }, [updated, refresh]);
  const result = query.data?.owner_id === owner && query.data.account === account.id ? query.data : undefined;
  if (!result || query.isError || query.isPaused) return <>
    {query.isError && <p role="alert" className="down">{venueError(query.error, t)}</p>}
    <Loading retry={query.isError || query.isPaused || query.data ? () => void refresh() : undefined} />
  </>;
  const item = result.statement;
  if (!item) return <section className="panel"><p>{w("statement_required")}</p></section>;
  const choose = (day?: number, before = selected.before) => setSelected({ day, before, offset: 0 });
  const days = result.days.some(d => d.day === item.day) ? result.days : [item, ...result.days];
  return <>
    <section className="panel statement-panel">
      <div className="live-line">
        <h2>{w("statements")}<span className={item.blocked ? "gold" : "up"}>{w(item.blocked ? "unmatched" : "matched")}</span></h2>
        <div className="live-buttons">
          <select value={item.day} aria-label={w("daySelect")} onChange={e => choose(Number(e.target.value))}>
            {days.map(d => <option key={d.day} value={d.day}>{d.date} UTC{d.blocked ? " · " + w("unmatched") : ""}</option>)}
          </select>
          {result.more && <button className="outline" onClick={() => choose(undefined, result.days[result.days.length - 1].day)}>
            {w("earlier")}</button>}
          {(selected.day != null || selected.before != null) && <button className="outline"
            onClick={() => setSelected({ offset: 0 })}>{w("latestDay")}</button>}
        </div>
      </div>
      {(!account.complete || account.changes.includes("resync_fill")) &&
        <p className="gold" role="status">{account.changes.map(c => liveLabel(c, t)).join(" · ")}</p>}
      {result.unresolved && result.unresolved.day !== item.day &&
        <button className="outline gold" onClick={() => choose(result.unresolved!.day, result.unresolved!.day + 1)}>
          {w("issueDate")} · {result.unresolved.date} UTC</button>}
      <div className="live-line"><b>{time(item.opened_at)} → {time(item.through)} UTC</b>
        <strong>{item.closing.usdt} USDT</strong></div>
      <p>{w("intervalHint")}</p>
      <Issue key={item.reference} path={path} item={item} disabled={disabled || query.isFetching} refresh={() => void refresh()} />
      <Table columns={[w("currency"), ...columns.map(col => w(col))]} rows={item.lines.map(line => ({
        key: line.asset, cells: [<b>{line.asset}</b>, ...columns.map(col => col === "difference"
          ? <b className={line.difference === "0" ? "up" : "down"}>{line[col]}</b> : line[col])],
      }))} />
    </section>
    <Curve days={result.days} item={item} />
    <Receipts account={account.id} item={item} page={offset => setSelected({ ...selected, day: item.day, offset })} />
  </>;
}
