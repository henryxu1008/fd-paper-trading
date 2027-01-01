import { useEffect, useLayoutEffect, useRef, useState } from "react";
import Decimal from "decimal.js";
import { IconAlertTriangle, IconRefresh, IconPlayerStop } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { liveOverview } from "./accountQueries";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Protected } from "./Wallet";
import { useExchange } from "./data";
import { Loading } from "./ui";
import { useT } from "./language";
import { liveText } from "./locales/venues";
import { accountName, active, command, endpoint, reducibleQuantity, venueError, type Account, type Action } from "./venueModel";
import { DetachedRecovery } from "./DetachedRecovery";
import { VenueConfirm } from "./VenueConfirm";
import { VenueRisk, RiskNotice } from "./VenueRisk";
import { automationText } from "./locales/automation";
import { VenueStream } from "./VenueStream";
import { VenueStatements } from "./VenueStatements";
import { CredentialPanel } from "./CredentialPanel";
import { VenueChecks, VenueOverview, time } from "./VenueOverview";
import { LivePlans, VenueOrders } from "./VenueOrders";
import type { Portfolio } from "./types";
import "./venues.css";

const tabs = ["overview", "statements", "risk", "orders", "plans", "checks"] as const;
type Modal = { action: Action; version: string; account: string };
const version = (a: Account) => JSON.stringify([a.id, a.review_id, a.venue, a.armed, a.halted, a.writable, a.synced_at,
  a.recovery, a.allow_auto, a.allow_swap, a.max_order, a.max_daily, a.max_leverage, a.plans, a.orders, a.instruments]);

function LiveAccounts({ user }: { user: Portfolio["user"] }) {
  const t = useT(), w = liveText(t);
  const { walletFailed } = useExchange();
  const query = useQuery(liveOverview(user.id));
  const [params, setParams] = useSearchParams();
  const [initial, setInitial] = useState<string>();
  const selected = params.get("account") ?? initial;
  const requested = params.get("instrument");
  const tab = tabs.find(key => key === params.get("tab")) ?? "overview";
  const [modal, setModal] = useState<Modal>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [halting, setHalting] = useState(false);
  const [revision, setRevision] = useState(0);
  // A slow account sync or placement may never block the emergency control.
  const inflight = useRef(new Set<string>());
  const state = query.data;
  // Pin the first choice. A stale deep link or a background directory change
  // must never switch the trade form to another account.
  const current = selected === undefined ? state?.accounts[0] : state?.accounts.find(a => a.id === selected);
  useLayoutEffect(() => setModal(undefined), [current?.id, tab, requested]);
  useEffect(() => {
    if (state?.owner_id !== user.id) return;
    if (selected === undefined && current) setInitial(current.id);
  }, [state, user.id, selected, current]);
  if (!state || state.owner_id !== user.id) return <>
    {query.error && <p className="down" role="alert">{venueError(query.error, t)}</p>}
    <Loading retry={query.isError || query.isPaused || state ? () => void query.refetch() : undefined} />
  </>;
  const stale = walletFailed || query.isError || query.isPaused;
  const clear = () => { setError(""); setNotice(""); };
  const confirm = (action: Action) => {
    if (!current) return;
    clear();
    setModal({ action, version: modalVersion(action, current), account: accountName(current) });
  };

  // Never queue a mutation for reconnection or store a password in the
  // query cache. After sending, get the authoritative state even on failure.
  async function send(path: string, data: object, requestId?: string) {
    const stop = path === "halt";
    if (stop ? inflight.current.has(path) : inflight.current.size > 0) return;
    const archive = path === "recovery/archive";
    const route = archive ? "/" + path : !current ? undefined
      : path === "risk" ? "/risk" : "/" + encodeURIComponent(current.id) + "/" + path;
    if (!route) return;
    const scope = path === "risk" ? automationText(t)("portfolio")
      : archive || !current ? w("detachedArchive") : accountName(current);
    inflight.current.add(path);
    setModal(undefined);
    if (stop) setHalting(true);
    setBusy(true);
    clear();
    const token = useAuth.getState().token;
    try {
      const result = await api.post<{ ok: boolean }>(endpoint + route, data,
        { timeout: path === "sync" ? 110000 : 60000 });
      if (token !== useAuth.getState().token) return;
      if (!result.data.ok) throw new Error("unconfirmed");
      setNotice(scope + " · " + w("submitDone"));
    } catch (err) {
      if (token === useAuth.getState().token) setError(scope + " · " + venueError(err, t)
        + (requestId ? " · " + requestId : ""));
    } finally {
      if (token === useAuth.getState().token) {
        if (path === "orders" || path === "plans" || path.endsWith("/amend")) setRevision(prev => prev + 1);
        await query.refetch();
      }
      inflight.current.delete(path);
      if (stop) setHalting(false);
      setBusy(inflight.current.size > 0);
    }
  }

  const modalVersion = (action: Action, a: Account) => {
    // Two position updates may share the same second-resolution sync timestamp.
    if (action.kind === "submit" && action.order.reduce_only) return version(a) + reducibleQuantity(a, action.order);
    return version(a) + (action.kind === "authorize" || action.kind === "resume" ? JSON.stringify(state.sources) : "");
  };
  const locked = busy || stale;
  const shared = { disabled: locked, confirm };
  return <section className="wallet live-page">
    <div className="page-top">
      <h1>{w("title")}</h1>
      <div className="wallet-links">
        <Link className="outline" to="/order-center?environment=live">{t("统一订单", "Unified orders")}</Link>
        <Link className="outline" to="/connections">{t("交易所测试账户", "Exchange test trading")}</Link>
        <button className="outline" disabled={busy || query.isFetching} onClick={() => { clear(); void query.refetch(); }}>
          <IconRefresh size={16} />{t("刷新", "Refresh")}
        </button>
      </div>
    </div>
    <div className="live-banner"><IconAlertTriangle size={19} /><strong>{w("risk")}</strong><span>{w("warning")}</span></div>
    {stale && <p role="alert" className="down">{w("venue_stale")}</p>}
    {error && <p role="alert" className="down">{error}</p>}
    {busy && <p role="status">{t("处理中…", "Working…")}</p>}
    {!busy && notice && <p role="status">{notice}</p>}
    {!!state.detached?.length && <DetachedRecovery reviews={state.detached} email={user.email} disabled={locked}
      archive={payload => void send("recovery/archive", payload)} />}
    <CredentialPanel key={current?.id} owner={user.id} managed={state.managed} publicQuotes={state.public_quotes}
      credential={current?.credential} />
    {state.accounts.length === 0 ? <>
      <section className="panel">
        <h2>{w("noAccounts")}</h2><p>{w("noKeys")}</p>{!state.managed && <code>FD_VENUE_ACCOUNTS_FILE</code>}
        <p>{t("本机账户编号", "Local account ID")} · <code>{user.id}</code></p>
      </section>
      <VenueChecks checks={state.checks} acceptance={state.acceptance} disabled={locked} />
    </> : <>
      <section className="panel live-accounts">
        <div className="live-line">
          <h2>{w("aggregate")} · {w("total")}</h2><strong>{state.total_usdt} USDT</strong>
        </div>
        <div className="live-select">{state.accounts.map(a =>
          <button key={a.id} disabled={busy} aria-pressed={current?.id === a.id}
            onClick={() => { clear(); setModal(undefined); setParams({ account: a.id }, { replace: true }); }}>
            <b>{accountName(a)}</b><span>{a.synced_at ? a.total_usdt + " USDT" : "—"}</span>
            {a.synced_at !== null && <small>{time(a.synced_at)} UTC</small>}
            {a.synced_at !== null && new Decimal(state.total_usdt).gt(0) &&
              <small>{w("share")} · {new Decimal(a.total_usdt).div(state.total_usdt).times(100).toFixed(2)}%</small>}
            <small className={a.matched && !a.unpriced.length ? "" : "gold"}>
              {w(a.catching_up ? "catchupShort" : !a.synced_at ? "absent" : a.unpriced.length ? "missing" : a.matched ? "matched" : "unmatched")}
            </small>
          </button>)}</div>
        {!current && <p role="alert" className="down">{w("unavailableAccount")}</p>}
      </section>
    </>}
    {current && <>
      <section className="panel">
        <div className="live-line">
          <h2>{accountName(current)}<span className={current.armed || current.halted ? "down" : "gold"}>
            {w(current.halted ? "halted" : !current.can_write ? "readonly" : active(current) ? "armed" : current.writable ? "ready" : "locked")}
          </span></h2>
          <div className="live-buttons">
            <button className="outline" disabled={busy || !!current.credential && current.credential.status !== "ready"}
              onClick={() => void send("sync", {})}>{w("sync")}</button>
            {current.armed && <button className="outline" disabled={locked}
              onClick={() => confirm({ kind: "disarm" })}>{w("disarm")}</button>}
            {current.can_write && !current.armed &&
              <button className="outline down" disabled={!current.writable || locked} onClick={() => confirm({ kind: "arm" })}>{w("arm")}</button>}
            {(current.can_write || current.armed || current.orders.length > 0) && <button className="live-danger" disabled={halting}
              onClick={() => confirm({ kind: "halt" })}><IconPlayerStop size={16} />{w("halt")}</button>}
          </div>
        </div>
        <VenueStream stream={current.stream} />
        <p>{w("rehearsal")} · {w(current.rehearsed ? "passed" : "unchecked")}</p>
        {current.can_write && <p>{w("limit")} {current.max_order} USDT · {w("daily")} {current.max_daily} USDT · {w("maxLeverage")} {current.max_leverage}×</p>}
        {current.recovery ? <div className="restore-review">
          <h3 className="gold">{w("holdTitle")}</h3>
          <p>{w("holdSteps")}</p>
          {!!current.recovery.missing_orders && <p role="alert" className="down">
            {w("absentOrders")} · {current.recovery.missing_orders} · {w("checkPrevious")}
          </p>}
          <dl className="live-checks">
            <div><dt>{w("lookupCount")}</dt><dd>{current.recovery.pending}</dd></div>
            {!!current.recovery.missing_orders && <>
              <div><dt>{w("restoredOrders")}</dt><dd>{w(current.recovery.restored_orders_verified ? "passed" : "unchecked")}</dd></div>
              <div><dt>{w("gapProgress")}</dt><dd>{current.recovery.reviewed_gaps ?? 0} / {current.recovery.missing_orders}</dd></div>
            </>}
            <div><dt>{w("holdOrders")}</dt><dd>{w(current.recovery.orders_verified ? "passed" : "unchecked")}</dd></div>
            <div><dt>{w("holdFunds")}</dt><dd>{w(current.recovery.funds_verified ? "passed" : "unchecked")}</dd></div>
          </dl>
          {!!current.recovery.unidentified_orders && <p className="down">{w("gapLegacy")} · {current.recovery.unidentified_orders}</p>}
          {!!current.recovery.gap_requests?.length && <p>{w("gapHint")}</p>}
          {current.recovery.gap_requests?.map(id => <div className="restore-gap" key={id}>
            <code>{id}</code>
            <button className="outline" disabled={!current.recovery?.funds_verified || locked}
              aria-label={w("gapReview") + " " + id}
              onClick={() => current.recovery && confirm({ kind: "gapReview", review: current.recovery, request_id: id })}>
              {w("gapReview")}
            </button>
          </div>)}
          <button className="outline" disabled={!current.recovery.can_confirm || locked}
            onClick={() => current.recovery && confirm({ kind: "recovery", review: current.recovery })}>
            {w("recovery")}
          </button>
        </div> : !current.writable && <p>{w("readyHint")}</p>}
      </section>
      {state.risk && tab !== "risk" && state.risk.accounts > 0 && !!state.risk.reasons.length &&
        <RiskNotice risk={state.risk} view={() => setParams({ account: current.id, tab: "risk" })} />}
      <div className="live-tabs">{tabs.map(key =>
        <button key={key} aria-pressed={tab === key} disabled={busy}
          onClick={() => setParams({ account: current.id, tab: key }, { replace: true })}>
          {key === "risk" ? automationText(t)("portfolio") : w(key)}</button>)}</div>
      {tab === "risk" && (state.risk ? <VenueRisk risk={state.risk} email={user.email} disabled={locked}
        send={data => void send("risk", data)} /> : <p>{w("venue_stale")}</p>)}
      {tab === "overview" && <VenueOverview account={current} />}
      {tab === "statements" && <VenueStatements key={current.id + current.review_id}
        account={current} owner={user.id} disabled={locked} updated={query.dataUpdatedAt} />}
      {tab === "orders" && <VenueOrders key={JSON.stringify([current.id, current.review_id, revision, requested])}
        requested={requested} account={current} {...shared} room={state.risk?.manual_room}
        refresh={id => void send("orders/" + encodeURIComponent(id) + "/refresh", {}, id)} />}
      {tab === "plans" && <LivePlans key={JSON.stringify([current.id, current.review_id, revision])} account={current} {...shared} sources={state.sources} />}
      {tab === "checks" && <VenueChecks acceptance={state.acceptance} checks={current.checks ?? state.checks} account={current}
        checkKeys={state.public_quotes && (current.credential?.status === "ready" || current.checks?.some(c => c.id === "credentials" && c.passed))
          ? () => confirm({ kind: "check_keys" }) : undefined}
        disabled={locked} />}
      {modal && <VenueConfirm action={modal.action} email={user.email} account={current}
        busy={modal.action.kind === "halt" ? halting : busy}
        close={() => setModal(undefined)} disabled={modal.account !== accountName(current) ||
          (modal.action.kind !== "halt" && (stale || modal.version !== modalVersion(modal.action, current)))}
        submit={credentials => {
          const op = command(modal.action);
          void send(op.path, { ...op.data, ...credentials }, op.data && "request_id" in op.data ? op.data.request_id : undefined);
        }} />}
    </>}
  </section>;
}

export default function Venues() {
  return <Protected>{wallet => <LiveAccounts key={wallet.user.id} user={wallet.user} />}</Protected>;
}
