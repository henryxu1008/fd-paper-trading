import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { IconArrowsExchange, IconRefresh } from "@tabler/icons-react";
import { demoOverview, liveOverview } from "./accountQueries";
import { awaiting, defaultPairs, resting, venues, type Connection } from "./connectionOrders";
import { accountName, instrumentId, tradingInstruments, type Account } from "./venueModel";
import { useT, sideLabel } from "./language";
import { accountText } from "./locales/tradingAccounts";
import { connectionText } from "./locales/connections";
import { liveText } from "./locales/venues";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import type { Market, Portfolio, Product } from "./types";
import "./trading-accounts.css";

type Choice = { kind: "paper" } | { kind: "demo" | "live"; id: string; version: string };
const demoChoice = (a: Connection) => ({
  kind: "demo" as const, id: a.venue, version: JSON.stringify([a.review_id, a.adapter, a.configured, a.enabled]),
});
const liveChoice = (a: Account) => ({
  kind: "live" as const, id: a.id, version: JSON.stringify([a.review_id, a.venue, a.adapter]),
});

// The caller scopes this hook to the authenticated owner. Never restore an
// execution target from local storage, a workspace, or an untrusted URL.
export function useTradingAccount(owner: string, resetBook: () => void) {
  const [choice, choose] = useState<Choice>({ kind: "paper" });
  const [open, show] = useState(false);
  const demo = useQuery({ ...demoOverview(owner), enabled: !!owner && (open || choice.kind === "demo") });
  const live = useQuery({ ...liveOverview(owner), enabled: !!owner && (open || choice.kind === "live") });
  const demos = !demo.isError && !demo.isPaused && demo.data?.owner_id === owner ? demo.data : undefined;
  const accounts = !live.isError && !live.isPaused && live.data?.owner_id === owner ? live.data : undefined;
  const connection = choice.kind === "demo" && demos?.connections.find(a =>
    a.venue === choice.id && demoChoice(a).version === choice.version);
  const account = choice.kind === "live" && accounts?.accounts.find(a =>
    a.id === choice.id && liveChoice(a).version === choice.version);
  function select(next: Choice) {
    if (choice.kind !== next.kind || (next.kind !== "paper" && choice.kind !== "paper" &&
      (choice.version !== next.version || choice.id !== next.id))) resetBook();
    choose(next);
    show(false);
  }
  function retry() {
    if (open || choice.kind === "demo") void demo.refetch();
    if (open || choice.kind === "live") void live.refetch();
  }
  return { choice, open, show, select, demos, accounts, retry, connection, account,
    loading: demo.isFetching || live.isFetching };
}
export type Directory = ReturnType<typeof useTradingAccount>;

export function AccountSwitch({ directory: d, wallet, busy }: {
  directory: Directory; wallet: Portfolio; busy: boolean;
}) {
  const t = useT(), w = accountText(t), c = connectionText(t);
  const selected = d.choice.kind === "paper" ? w("paper")
    : d.connection ? venues[d.connection.venue] : d.account ? w("live") + " · " + d.account.id : w("missing");
  return <>
    <button className="account-switch" disabled={busy} aria-label={w("select")} aria-haspopup="dialog"
      onClick={() => d.show(true)}><span>{selected}</span><IconArrowsExchange size={16} /></button>
    {d.open && <Dialog title={w("select")} close={() => d.show(false)}>
      <p>{w("reset")}</p>
      <div className="trade-accounts">
        <button disabled={busy} aria-pressed={d.choice.kind === "paper"} onClick={() => d.select({ kind: "paper" })}>
          {w("paper")}<small>{wallet.risk?.spendable ?? wallet.available} USDT</small></button>
        {d.demos?.connections.map(a => <button key={a.venue} disabled={busy}
          aria-pressed={d.connection === a} onClick={() => d.select(demoChoice(a))}>
          {venues[a.venue]}<small>{w("demo")} · {c(a.configured ? a.enabled ? "ready" : "disabled" : "missing")}</small>
        </button>)}
        {d.accounts?.accounts.map(a => <button key={a.id} disabled={busy} aria-pressed={d.account === a}
          onClick={() => d.select(liveChoice(a))}>
          {accountName(a)}<small>{w("live")} · {a.synced_at ? a.total_usdt + " USDT" : "—"}</small>
        </button>)}
      </div>
      {d.loading ? <p role="status">{w("loading")}</p> : (!d.accounts || !d.demos) &&
        <button className="outline" onClick={d.retry}>{w("retry")}</button>}
    </Dialog>}
  </>;
}

export function ExternalAccount({ directory: d, product, market, stale }: {
  directory: Directory; product: Product; market: Market; stale: boolean;
}) {
  const t = useT(), w = accountText(t), l = liveText(t);
  const { account, connection } = d;
  const { symbol, base } = market;
  const type = product === "futures" ? "swap" : product;
  const choices = account ? tradingInstruments(account).filter(i => i.product === type && i.symbol === symbol) : [];
  const demoMarket = connection && product === "spot" && (connection.adapter?.spot_symbols ?? defaultPairs).includes(symbol);
  const supported = choices.length > 0 || demoMarket;
  const orders = account ? account.orders.filter(o => o.product === type && o.symbol === symbol)
    : d.demos?.orders.filter(o => connection && o.venue === connection.venue && o.symbol === symbol) ?? [];
  const open = orders.filter(o => resting(o) || awaiting(o));
  const funds = account && account.balances.find(b => b.asset === (type === "spot" ? base : "USDT"));
  const positions = account && type === "swap" ? account.positions.filter(p => p.symbol === symbol) : [];
  const target = account ? "/venues?account=" + encodeURIComponent(account.id)
    : connection ? "/connections?venue=" + connection.venue : "";
  const filters: Record<string, string> = account ? { environment: "live", account: account.id, venue: account.venue, symbol }
    : { environment: "demo", venue: connection ? connection.venue : "", symbol };
  return <section id="order" tabIndex={-1} className="panel order-ticket external-account">
    <header><b>{w("snapshot")}</b><button className="icon-button" disabled={d.loading} aria-label={w("retry")}
      onClick={d.retry}><IconRefresh size={16} /></button></header>
    {stale || !target ? <p role="status">{d.loading ? w("loading") : w("missing")}</p> : <>
      <strong>{account ? accountName(account) : connection && venues[connection.venue]}</strong>
      <p className="gold">{w("warning")}</p>
      {account && <small>{account.synced_at ? utc(account.synced_at, true) + " UTC" : "—"}</small>}
      {!supported ? <p>{w("unsupported")}</p> : <>
        <dl>
          {account && <div><dt>{w("free")}</dt><dd>{funds ? funds.free + " " + funds.asset : "—"}</dd></div>}
          {positions.map(p => <div key={p.side + p.margin_mode}><dt>{w("exposure")} · {t(...sideLabel[p.side])}</dt>
            <dd>{p.quantity} · {l(p.margin_mode)}</dd></div>)}
          <div><dt>{account ? w("pending") : w("records")}</dt><dd>{open.length}</dd></div>
        </dl>
        <Link className="outline" to={"/order-center?" + new URLSearchParams(filters)}>{w("orders")}</Link>
        {choices.map(i => <Link key={instrumentId(i)} className="outline"
          to={target + "&tab=orders&instrument=" + encodeURIComponent(instrumentId(i))}>
          {w("ticket")} · {symbol} {i.product === "swap" && l(i.margin_mode)}</Link>)}
        {demoMarket && connection && connection.configured && connection.enabled &&
          <Link className="outline" to={target + "&symbol=" + symbol}>{w("ticket")} · {symbol}</Link>}
      </>}
      <Link className="text-action" to={target}>{w("manage")}</Link>
    </>}
  </section>;
}
