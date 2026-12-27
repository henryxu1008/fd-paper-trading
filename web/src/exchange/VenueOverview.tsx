import Decimal from "decimal.js";
import { useState } from "react";
import { Link } from "react-router-dom";
import { IconDownload } from "@tabler/icons-react";
import { api } from "../api/client";
import { downloadBlob } from "./CsvButton";
import { useAuth } from "../store/auth";
import { Table } from "./Wallet";
import { utc } from "./format";
import { sideLabel, useT } from "./language";
import { liveLabel, liveText } from "./locales/venues";
import { connectionText } from "./locales/connections";
import { endpoint, type Account, type Overview } from "./venueModel";

const Exact = Decimal.clone({ precision: 110 });
export const time = (at: number | null) => at === null ? "—" : utc(at, true);
const scopes = ["history", "fills", "events"] as const;
const show = (value: string | null, unit = "") => value == null ? "—" : value + " " + unit;
const eventLabel = (code: string | null, t: ReturnType<typeof useT>) => {
  if (!code) return "—";
  if (code === "BUY" || code === "SELL") return t(...sideLabel[code]);
  if (code === "submitting" || code === "open" || code === "filled" || code === "partial" || code === "canceled" ||
      code === "rejected" || code === "unknown" || code === "cancel_pending") return connectionText(t)(code);
  return liveLabel(code, t);
};

export function VenueOverview({ account: a }: { account: Account }) {
  const t = useT(), w = liveText(t);
  const [scope, setScope] = useState<typeof scopes[number]>("history");
  const events = a.events.filter(e => scope === "history" ? e.kind === "order" :
    scope === "fills" ? e.kind === "fill" : e.kind === "liquidation" || e.kind === "funding");
  const changes = a.changes.filter(c => !a.catching_up || c !== "incomplete");
  const danger = (ratio: string | null) => a.venue === "okx" && (ratio === null || new Decimal(ratio).lte("1.2"));
  return <>
    <section className="panel live-change">
      <div className="live-line"><h2>{w("differences")}</h2>
        <b className={a.matched ? "up" : "gold"}>{w(a.catching_up ? "catchup" : !a.synced_at ? "absent" : !a.complete ? "incomplete" : a.matched ? "matched" : "unmatched")}</b>
      </div>
      {changes.length > 0 && <ul>{changes.map((c, i) => <li key={i}>{liveLabel(c, t)}</li>)}</ul>}
      {a.unpriced.length > 0 && <p className="gold">{w("unpriced")} · {a.unpriced.join(", ")}</p>}
    </section>
    <section className="panel"><h2>{w("balance")}</h2>
      <Table columns={[w("currency"), w("available"), w("lockedFunds"), w("full"), w("mark") + " (USDT)", w("value") + " (USDT)"]}
        rows={a.balances.map(b => ({ key: b.asset, cells: [
          <b>{b.asset}</b>, b.free, b.locked, b.total, b.price ?? "—",
          b.price == null || new Decimal(b.price).lte(0) ? <span className="gold">{w("missing")}</span> : new Exact(b.total).times(b.price).toFixed(),
        ] }))} />
    </section>
    <section className="panel"><h2>{w("positions")}</h2>
      {a.positions.some(p => danger(p.margin_ratio)) && <p className="down" role="alert">{w("warningMargin")}</p>}
      <Table columns={[w("swap"), w("side"), w("quantity"), w("mark"), w("exposure") + " (USDT)", w("liquidation"), w("ratio")]}
        rows={a.positions.map((p, i) => ({ key: i, cells: [
          <b>{p.symbol}</b>, <span>{t(...sideLabel[p.side])} · {w(p.margin_mode)} {show(p.leverage, "×")}</span>,
          p.quantity, show(p.mark_price), show(p.notional), show(p.liquidation_price),
          <b className={danger(p.margin_ratio) ? "down" : ""}>{show(p.margin_ratio)}</b>,
        ] }))} />
    </section>
    <section className="panel">
      <div className="live-tabs">{scopes.map(s => <button key={s} aria-pressed={s === scope}
        onClick={() => setScope(s)}>{w(s)}</button>)}</div>
      <Table columns={[t("时间 (UTC)", "Time (UTC)"), w("instrument"), w("side"), w("quantity"), w("tradePrice"), w("fees"), t("状态", "Status")]}
        rows={events.map(e => ({ key: [e.kind, e.id, e.symbol, e.product].join("/"), cells: [
          <details><summary>{time(e.at)}</summary><code>{e.id}</code></details>,
          e.symbol + " · " + w(e.product), e.kind === "funding" || e.kind === "liquidation" ?
            w(e.kind === "funding" ? "funding" : "liquidationEvent") : eventLabel(e.side, t),
          show(e.quantity), show(e.price), show(e.fee, e.fee_asset ?? ""), eventLabel(e.status, t),
        ] }))} />
    </section>
  </>;
}

function SiteChecks({ matrix }: { matrix: NonNullable<Overview["acceptance"]> }) {
  const t = useT(), w = liveText(t);
  const label = (id: string) => liveLabel("site_" + id, t);
  return <section className="panel site-checks">
    <div className="live-line">
      <h2>{w("siteTitle")}</h2>
      <strong className={matrix.complete ? "up" : "gold"}>
        {matrix.checks.filter(row => row.status === "passed").length} / {matrix.checks.length}
      </strong>
    </div>
    <p><strong className={matrix.complete ? "up" : "gold"}>
      {w(matrix.complete ? "siteReady" : "siteBlocked")}</strong> · {w("siteNote")}</p>
    {matrix.scope === "mismatch" && <p role="alert" className="down">{w("siteMismatch")}</p>}
    {!!matrix.blockers?.length && <p className="gold">{w("siteOutstanding")} · {matrix.blockers.map(label).join(" / ")}</p>}
    {matrix.checks.concat(matrix.emulator ? [{ ...matrix.emulator, id: "emulator" }] : []).map(row => {
      const status = <span className={row.status === "passed" ? "up" : row.status === "failed" ? "down" : "gold"}>
        {label(row.status)}
      </span>;
      if (!row.measured_at) return <div key={row.id} className="live-line">{label(row.id)}{status}</div>;
      return <details key={row.id}>
        <summary>{label(row.id)}{status}</summary>
        <p>{time(row.measured_at)} UTC · {label(row.disposition ?? "pending")}</p>
        <dl className="live-checks">{Object.entries(row.measures ?? {}).map(([key, value]) =>
          <div key={key}><dt>{label(key)}</dt><dd>{value}</dd></div>)}</dl>
      </details>;
    })}
    {matrix.decision && <div className="live-line"><b>{w("siteDecision")}</b>
      <span>{label(matrix.decision)}{matrix.reviewed_at ? " · " + time(matrix.reviewed_at) + " UTC" : ""}</span>
    </div>}
    {!!matrix.incidents?.length && <details>
      <summary>{w("siteIncidents")} · {matrix.incidents.length}</summary>
      {matrix.incidents.map((item, i) => <p key={i}>
        {label(item.check)} · {label(item.disposition)} · {time(item.at)} UTC
        {item.resolved_at ? " → " + time(item.resolved_at) + " UTC" : ""}
      </p>)}
    </details>}
  </section>;
}

export function VenueChecks({ checks, account, acceptance, checkKeys, disabled }: {
  checks: Overview["checks"]; acceptance?: Overview["acceptance"]; account?: Account; checkKeys?: () => void; disabled?: boolean;
}) {
  const t = useT(), w = liveText(t);
  const [downloading, setDownloading] = useState(false);
  const [failed, setFailed] = useState(false);
  async function report() {
    const token = useAuth.getState().token;
    setDownloading(true);
    setFailed(false);
    try {
      const { data } = await api.get<Blob>(endpoint + "/release-report", { responseType: "blob", timeout: 15000 });
      if (token === useAuth.getState().token) downloadBlob(data, "release-6.5.json");
    } catch { setFailed(true); }
    finally { setDownloading(false); }
  }
  const audit = (action: string) => {
    const code = action.replace(/^plan_(?!blocked$)/, "");
    if (code === "restore_gap" || code === "restore_review" || code === "restore_archive") return w(code);
    if (code === "fetch") return w("checkOrder");
    if (code === "revoke") return w("revoke");
    if (code === "place") return w("submit");
    return eventLabel(code, t);
  };
  return <>
    <section className="panel">
      <h2>{w("checks")}</h2>
      <dl className="live-checks">{checks.map(c => <div key={c.id}>
        <dt>{liveLabel(c.id, t)}</dt><dd className={c.passed ? "up" : "gold"}>{w(c.passed ? "passed" : "unchecked")}</dd>
      </div>)}</dl>
      <div className="live-buttons">
        {checkKeys && <button className="outline" disabled={disabled} onClick={checkKeys}>{w("check_keys")}</button>}
        <Link className="outline" to={account?.venue === "binance" ? "/connections" : "/connections?venue=okx"}>
          {w("openDemo")}
        </Link>
        <button className="outline" disabled={downloading || disabled} onClick={() => void report()}>
          <IconDownload size={16} />{w("report")}
        </button>
      </div>
      {failed && <p className="down" role="alert">{t("导出失败", "Export failed")}</p>}
      {account?.keys_checked_at && <p>{w("verified_keys")} · {time(account.keys_checked_at)} UTC</p>}
      <p>{w("releaseNote")}</p>
      <p>{w("readyHint")}</p>
      <p>{w("restarts")}</p>
      <code>LIVE_PRODUCTION_ENABLED=1 · FD_VENUE_EXECUTION=1 · LIVE_KILL_SWITCH=0</code>
    </section>
    {acceptance && <SiteChecks matrix={acceptance} />}
    {account && <section className="panel"><h2>{w("audit")}</h2>
      <Table columns={[t("时间 (UTC)", "Time (UTC)"), t("操作", "Actions")]}
        rows={account.audit.map((e, i) => ({ key: i, cells: [time(e.at), audit(e.action)] }))} />
    </section>}
  </>;
}
