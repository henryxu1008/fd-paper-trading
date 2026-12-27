import { useLayoutEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { IconArrowRight, IconPlugConnected, IconRefresh } from "@tabler/icons-react";
import { Link, useSearchParams } from "react-router-dom";
import { demoOverview } from "./accountQueries";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Protected, Table } from "./Wallet";
import { useExchange } from "./data";
import { Loading } from "./ui";
import { utc } from "./format";
import { sideLabel, useT } from "./language";
import { connectionText } from "./locales/connections";
import { ConfirmOrder, ConnectionTicket, type Intent } from "./ConnectionTicket";
import { DemoRehearsal } from "./DemoRehearsal";
import { VenueStream } from "./VenueStream";
import { CredentialPanel } from "./CredentialPanel";
import {
  awaiting, connectionError, endpoint, defaultPairs, asset, type Rules, type Adapter, registrationHosts, resting, venues, type Connection, type DemoSite,
  type Order, type Snapshot, type Ticket,
} from "./connectionOrders";
import type { Portfolio } from "./types";
import "./connections.css";

function Setup({ owner, connection, site = "global" }: { owner: string; connection: Connection; site?: DemoSite | null }) {
  const w = connectionText(useT());
  const prefix = "FD_SANDBOX_" + connection.venue.toUpperCase() + "_";
  return <div className="panel venue-setup">
    <h2>{w("setup")}</h2>
    {connection.credential?.source !== "system" && <p>{w("help")}</p>}
    {connection.venue === "okx" && <>
      <p>{w("okxHelp")}</p>
      <details className="okx-credentials">
        <summary>{w("okxWhere")}</summary>
        <ol>
          <li>{w("okxPhrase")}</li>
          <li>{w("okxKeys")}</li>
          <li>{w("okxVerify")}</li>
        </ol>
      </details>
      <a className="text-action" href="https://www.okx.com/account/my-api?go-demo-trading=1"
        target="_blank" rel="noreferrer">{w("okxApply")} ↗</a>
    </>}
    {connection.credential?.source !== "system" && <dl>
      {connection.venue === "okx" && <><dt>{w("okxSite")}</dt>
        <dd>{site && registrationHosts[site]}<code>{prefix}SITE={site ?? "?"}</code></dd></>}
      <dt>{w("owner")}</dt><dd><code>{prefix}OWNER={owner}</code></dd>
      <dt>{w("credentials")}</dt>
      <dd><code>{prefix}KEY</code><code>{prefix}SECRET</code>
        {connection.venue === "okx" && <code>{prefix}PASSPHRASE</code>}</dd>
      <dt>{w("enable")}</dt><dd><code>{prefix}ENABLED=1</code></dd>
    </dl>}
  </div>;
}

function History({ orders, unknown, configured, disabled, refresh, preview }: {
  orders: Order[]; unknown: Ticket[]; configured: boolean; disabled: boolean;
  refresh: (order: Ticket) => void; preview: (intent: Intent) => void;
}) {
  const t = useT(), w = connectionText(t);
  return <section className="panel venue-orders">
    <h2>{w("history")}</h2>
    <p>{w("scope")}</p>
    {orders.some(awaiting) && <p className="gold" role="status">{w("uncertain")}</p>}
    <Table columns={[
      t("交易对", "Pair"), t("方向", "Side"), t("委托价格", "Limit price") + " (USDT)",
      t("成交 / 委托量", "Filled / Ordered"), t("状态", "Status"), w("updated"), t("操作", "Actions"),
    ]} rows={orders.map(order => ({
      key: order.request_id,
      cells: [
        <details><summary>{asset(order.symbol)}/USDT</summary><dl>
          <dt>{w("request")}</dt><dd>{order.request_id}</dd>
          <dt>{w("client")}</dt><dd>{order.client_id}</dd>
          <dt>{w("remote")}</dt><dd>{order.venue_order_id ?? "—"}</dd>
          <dt>{t("委托时间 (UTC)", "Placed (UTC)")}</dt><dd>{utc(order.created_at, true)}</dd>
        </dl></details>,
        <span className={order.side === "BUY" ? "up" : "down"}>{t(...sideLabel[order.side])}</span>, order.price,
        (order.filled ?? "—") + " / " + order.quantity,
        <strong className={awaiting(order) ? "gold" : order.status === "rejected" ? "down" : ""}>{w(order.status)}</strong>,
        utc(order.updated_at, true),
        resting(order) || awaiting(order) ? <div className="venue-actions">
          <button className="text-action" disabled={disabled || !configured} onClick={() => refresh(order)}>{w("sync")}</button>
          {resting(order) && <button className="outline"
            disabled={disabled || !configured || unknown.some(u => u.request_id === order.request_id)}
            onClick={() => preview({ kind: "cancel", order })}>{w("cancel")}</button>}
        </div> : "—",
      ],
    }))} />
  </section>;
}

function Dashboard({ user }: { user: Portfolio["user"] }) {
  const t = useT(), w = connectionText(t);
  const { walletFailed } = useExchange();
  const cache = useQueryClient();
  const options = demoOverview(user.id);
  const { queryKey } = options;
  const query = useQuery(options);
  const [params, setParams] = useSearchParams();
  const selected = params.get("venue");
  const requested = params.get("symbol");
  const [intent, setIntent] = useState<Intent>();
  const [checking, setChecking] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [markets, setMarkets] = useState<{ key: string; rules: Rules[] }>();
  const [unknown, setUnknown] = useState<Ticket[]>([]);
  const [revision, setRevision] = useState(0);
  const state = query.data;
  const connections = state?.connections ?? [];
  const current = selected !== null ? connections.find(c => c.venue === selected) : connections.find(c => c.enabled && c.configured)
    ?? connections.find(c => c.configured) ?? connections[0];
  // History navigation can change the ticket without clicking the venue switch.
  useLayoutEffect(() => setIntent(undefined), [current?.venue, requested]);
  const stale = query.isError || query.isPaused;
  const clear = () => { setNotice(""); setError(""); };
  const reload = () => { clear(); void query.refetch(); };
  if (state?.owner_id === user.id && selected !== null && !current)
    return <button className="outline" onClick={() => setParams({}, { replace: true })}>{w("venue")}</button>;
  if (!state || state.owner_id !== user.id || !current) return <Loading retry={stale || state ? reload : undefined} />;
  const { configured, enabled, venue, review_id } = current;
  const orders = state.orders.filter(o => o.venue === venue);
  const adapterKey = JSON.stringify([venue, current.adapter, current.review_id]);
  const rules = markets?.key === adapterKey ? markets.rules : undefined;
  const candidates = current.adapter?.spot_symbols ?? defaultPairs;
  const symbols = rules ? candidates.filter(s => rules.some(r => r.symbol === s)) : candidates;
  const preview = (next: Intent) => {
    clear();
    setIntent({ ...next, adapterKey, reviewId: current.review_id, host: current.adapter?.rest_host });
  };

  async function record(order: Order) {
    const token = useAuth.getState().token;
    await cache.cancelQueries({ queryKey });
    if (token !== useAuth.getState().token) return;
    cache.setQueryData<Snapshot>(queryKey, old => {
      if (!old || old.owner_id !== user.id) return old;
      return { ...old, orders: [order, ...old.orders.filter(o => o.request_id !== order.request_id || o.venue !== order.venue)] };
    });
    setUnknown(prev => prev.filter(p => p.request_id !== order.request_id));
    setNotice(venues[order.venue] + " · " + asset(order.symbol) + "/USDT · " + w(order.status));
    void query.refetch();
  }
  async function check(order?: Ticket) {
    const token = useAuth.getState().token;
    clear();
    setChecking(true);
    try {
      if (order) {
        const response = await api.post<Order>(endpoint + "/" + order.venue + "/orders/" + order.request_id + "/refresh", {}, { timeout: 20000 });
        if (token === useAuth.getState().token) await record(response.data);
      } else {
        const { data } = await api.post<{ ok: true; adapter?: Adapter; instruments?: Rules[] }>(
          endpoint + "/" + venue + "/check", {}, { timeout: 20000 });
        if (token === useAuth.getState().token && data.ok) {
          if (data.instruments) setMarkets({ key: JSON.stringify([venue, data.adapter, review_id]), rules: data.instruments });
          setNotice(venues[venue] + " · " + w("passed"));
        }
      }
    } catch (err) { setError(connectionError(err, t)); }
    finally { setChecking(false); }
  }
  function done(order?: Order) {
    if (!intent) return;
    setIntent(undefined);
    if (intent.kind === "place") setRevision(n => n + 1);
    if (order) void record(order);
    else {
      setUnknown(prev => [...prev.filter(p => p.request_id !== intent.order.request_id), intent.order]);
      void query.refetch();
    }
  }
  const locked = checking || stale || walletFailed;
  return <section className="wallet connections-page">
    <div className="page-top">
      <h1>{w("title")}</h1>
      <div className="wallet-links">
        <Link className="outline" to="/order-center?environment=demo">{t("统一订单", "Unified orders")}</Link>
        <Link className="outline" to="/orders">{w("local")}<IconArrowRight size={15} /></Link>
        <button className="outline" disabled={query.isFetching || checking} onClick={reload}><IconRefresh size={16} />{w("reload")}</button>
      </div>
    </div>
    <p>{w("mode")}</p>
    <CredentialPanel key={venue} owner={user.id} publicQuotes={state.public_quotes} credential={current.credential} demo />
    <VenueStream stream={current.stream} />
    {venue === "okx" && <DemoRehearsal key={user.id + "/" + adapterKey} site={state.okx_site} symbols={candidates}
      email={user.email} enabled={enabled} configured={configured}
      disabled={locked} receipt={state.okx_rehearsal} reload={() => query.refetch()} />}
    <div className="venue-layout">
      <div className="panel venue-list">
        <h2><IconPlugConnected size={20} />{w("venue")}</h2>
        {connections.map(c => <button key={c.venue} aria-pressed={c.venue === venue} disabled={checking}
          onClick={() => { clear(); setIntent(undefined); setParams({ venue: c.venue }, { replace: true }); }}>
          <strong>{venues[c.venue]}</strong>
          <span className={c.configured ? c.enabled ? "up" : "gold" : "neutral"}>
            {w(c.configured ? c.enabled ? "ready" : "disabled" : "missing")}
          </span>
        </button>)}
        {configured && <button className="outline" onClick={() => void check()} disabled={locked}>{w("check")}</button>}
      </div>
      {configured && enabled ? (requested !== null && !symbols.includes(requested) ?
        <div className="panel"><p role="status" className="gold">{w("noMarkets")}</p>
          <button className="outline" onClick={() => setParams({ venue }, { replace: true })}>{t("交易对", "Pair")}</button>
        </div> : symbols.length ?
        <ConnectionTicket key={JSON.stringify([adapterKey, revision, symbols, requested])} venue={venue} initial={requested} disabled={locked}
          symbols={symbols} rules={rules} preview={preview} /> :
        <div className="panel"><p role="status" className="gold">{w("noMarkets")}</p></div>) :
        <Setup connection={current} owner={state.owner_id} site={state.okx_site} />}
    </div>
    {stale && <p className="down" role="alert">{w("stale")}</p>}
    {error && <p className="down" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {unknown.map(ticket => <div role="alert" className="venue-uncertain" key={ticket.request_id}>
      <strong>{venues[ticket.venue]} · {w("uncertain")}</strong>
      <p>{w("request")} · {ticket.request_id}</p>
      <button className="outline" disabled={checking} onClick={() => void check(ticket)}>{w("sync")}</button>
    </div>)}
    <History orders={orders} unknown={unknown} configured={configured} disabled={locked} refresh={check} preview={preview} />
    {intent && intent.order.venue === venue && <ConfirmOrder email={user.email} intent={intent} close={() => setIntent(undefined)} done={done}
      reload={reload} disabled={locked || intent.adapterKey !== adapterKey || intent.reviewId !== current.review_id
        || !configured || venue !== intent.order.venue || (intent.kind === "place"
        ? !enabled || !symbols.includes(intent.order.symbol) : !orders.some(o => o.request_id === intent.order.request_id && resting(o)))} />}
  </section>;
}

export default function Connections() {
  return <Protected>{wallet => <Dashboard key={wallet.user.id} user={wallet.user} />}</Protected>;
}
