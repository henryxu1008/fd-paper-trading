import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { IconAdjustmentsHorizontal, IconAlertTriangle, IconChevronLeft, IconChevronRight, IconRefresh, IconSearch } from "@tabler/icons-react";
import { api } from "../api/client";
import { Protected } from "./Wallet";
import { useExchange } from "./data";
import { useMedia } from "./useMedia";
import { useT, sideLabel } from "./language";
import { ModeRoute, useTrial } from "./TrialProvider";
import { trialText } from "./locales/trial";
import { orderText } from "./locales/orderCenter";
import { connectionText } from "./locales/connections";
import { labels } from "./venueModel";
import { utc } from "./format";
import { Loading } from "./ui";
import { accountName, environments, orderDetails, orderLists, path, rowKey, sources, status, views, type Page, type CenterOrder, type Filters } from "./orderCenterModel";
import { ExecutionReport } from "./ExecutionQuality";
import { OrderViews } from "./OrderViews";
import { OrderTimeline } from "./OrderTimeline";
import "./order-center.css";

function OrderRow({ row, current, select }: {
  row: CenterOrder; current: boolean; select: (button: HTMLButtonElement) => void;
}) {
  const t = useT(), w = orderText(t);
  return <button className="oc-row" aria-expanded={current} aria-controls="order-timeline"
    onClick={event => select(event.currentTarget)}>
    <span className="sr-only">{t("查看该订单详情", "View order details")} </span>
    <span className="oc-market">
      <b>{row.symbol}</b>
      <span className={"oc-env " + row.environment}>{w(row.environment)}</span>
      <small>{row.environment !== "paper" && accountName(row, t) + " · "}{w(row.source)}</small>
    </span>
    <span className="oc-size">
      <b className={row.side === "BUY" || row.side === "LONG" ? "up" : row.side === "SELL" || row.side === "SHORT" ? "down" : ""}>
        {row.side && t(...sideLabel[row.side])}</b>
      <small>{row.filled ?? "—"} / {row.quantity ?? "—"}</small>
    </span>
    <span className="oc-state">
      <b className={row.attention ? "gold" : ""}>{row.attention && <IconAlertTriangle size={14} aria-label={w("attention")} />}
        {status(row.status, t)}</b>
      {row.attention === "liquidated" && row.status !== "LIQUIDATED" && <small>{w("liquidated")}</small>}
      <time>{utc(row.updated_at, true)}</time>
    </span>
    <IconChevronRight size={17} aria-hidden />
  </button>;
}

function Center({ owner }: { owner: string }) {
  const t = useT(), w = orderText(t);
  const trial = useTrial();
  const [params] = useSearchParams();
  const [filters, setFilters] = useState<Filters>(() => {
    const environment = trial ? "paper" : environments.find(v => params.get("environment") === v);
    const account = params.get("account") ?? "", symbol = params.get("symbol") ?? "", q = params.get("q") ?? "";
    return {
      environment,
      venue: environment !== "paper" && ["binance", "okx"].includes(params.get("venue") ?? "")
        ? params.get("venue")! : undefined,
      account: environment === "live" && /^[a-z][a-z0-9_-]{0,31}$/.test(account) ? account : undefined,
      symbol: /^[A-Z0-9_.-]{1,16}$/.test(symbol) ? symbol : undefined, q: /^[A-Za-z0-9_.:-]{1,64}$/.test(q) ? q : undefined,
    };
  });
  const [pages, setPages] = useState<string[]>([]);
  const [selected, setSelected] = useState("");
  // A successful lookup can move a row out of the active filter. Keep
  // the final receipt visible until the user changes selection or page.
  const [pinned, setPinned] = useState<CenterOrder>();
  const [expanded, setExpanded] = useState(false);
  const [symbol, setSymbol] = useState(filters.symbol ?? "");
  const [id, setId] = useState(filters.q ?? "");
  const region = useRef<HTMLDivElement>(null);
  const compact = useMedia("(max-width: 860px)");
  const opener = useRef<HTMLButtonElement>();
  const cache = useQueryClient();
  const { walletFailed } = useExchange();
  const query = useQuery({
    queryKey: [...orderLists(owner), filters, pages.at(-1)], gcTime: 0, retry: false,
    queryFn: async ({ signal }) => (await api.get<Page>(path, { signal, params: { ...filters, before: pages.at(-1) } })).data,
  });
  const data = query.data?.owner_id === owner ? query.data : undefined;
  const rows = data?.items ?? [];
  const focusKey = selected || (pinned && rowKey(pinned));
  const item = rows.find(x => rowKey(x) === focusKey) ?? pinned ?? rows[0];
  const pin = useCallback((row: CenterOrder, focus = true) => {
    setPinned(row);
    if (focus) setSelected(rowKey(row));
  }, []);
  const resetPage = (next: string[]) => { setPages(next); setSelected(""); setPinned(undefined); };
  const change = (next: Filters) => { setFilters(trial ? { ...next, environment: "paper" } : next); resetPage([]); };
  function choose(key: keyof Filters, value: string) {
    const next = { ...filters, [key]: value || undefined };
    if (key === "environment" && value !== "live") next.account = undefined;
    if (key === "environment" && value === "paper") next.venue = undefined;
    if (key === "account" && value) next.environment = "live";
    change(next);
  }
  const reload = () => {
    void cache.invalidateQueries({ queryKey: orderLists(owner) });
    void cache.invalidateQueries({ queryKey: orderDetails(owner) });
  };
  const stale = query.isError || query.isPaused || walletFailed || !!query.data && !data;
  useLayoutEffect(() => {
    if (compact && selected) {
      region.current?.querySelector<HTMLButtonElement>(".oc-back")?.focus({ preventScroll: true });
      region.current?.scrollIntoView?.({ block: "start" });
    } else if (!selected && opener.current) {
      const previous = opener.current;
      opener.current = undefined;
      if (compact) {
        const target = previous.isConnected ? previous : region.current?.querySelector<HTMLButtonElement>(".oc-row");
        (target ?? region.current)?.focus();
      }
    }
  }, [selected, compact]);
  function select(key: string) {
    setSelected(key);
    setPinned(undefined);
  }
  return <section className="wallet order-center">
    <header className="page-top">
      <h1>{w("title")}</h1>
      <div className="wallet-links">
        <button className="outline" onClick={reload} disabled={query.isFetching}>
          <IconRefresh size={16} />{t("刷新", "Refresh")}</button>
      </div>
    </header>
    <OrderViews local={false} symbol={filters.symbol} />
    <p className="oc-hint">{trial ? trialText(t)("mode") : w("hint")}</p>
    <button className="outline oc-expand" aria-controls="oc-filters" aria-expanded={expanded}
      onClick={() => setExpanded(value => !value)}>
      <IconAdjustmentsHorizontal size={16} />{w("filters")}
      {Object.entries(filters).filter(([key, value]) => key !== "view" && value).map(([key, value]) =>
        <b key={key}>{key === "environment" || key === "source" ? w(value as CenterOrder["environment"] | CenterOrder["source"]) : value}</b>)}
    </button>
    <form id="oc-filters" className="panel oc-filters" onSubmit={e => {
      e.preventDefault();
      change({ ...filters, symbol: symbol.trim().toUpperCase() || undefined, q: id.trim() || undefined });
      setExpanded(false);
    }}>
      <div className="oc-options">
        {!trial && <><label>{w("environment")}
          <select value={filters.environment ?? ""} onChange={e => choose("environment", e.target.value)}>
            <option value="">{t("全部", "All")}</option>
            {environments.map(env => <option key={env} value={env}>{w(env)}</option>)}
          </select>
        </label>
        <label>{w("venue")}
          <select value={filters.venue ?? ""} onChange={e => choose("venue", e.target.value)} disabled={filters.environment === "paper"}>
            <option value="">{w("allVenues")}</option>
            {Object.entries(labels).map(([v, name]) => <option key={v} value={v}>{name}</option>)}
          </select>
        </label>
        <label>{w("account")}
          <select value={filters.account ?? ""} onChange={e => choose("account", e.target.value)}
            disabled={!!filters.environment && filters.environment !== "live"}>
            <option value="">{w("accounts")}</option>
            {Array.from(new Set([...(data?.accounts ?? []), filters.account])).map(a => a && <option key={a}>{a}</option>)}
          </select>
        </label></>}
        <label>{t("订单来源", "Order source")}
          <select value={filters.source ?? ""} onChange={e => choose("source", e.target.value)}>
            <option value="">{w("allSources")}</option>
            {sources.filter(s => !trial || (s !== "rehearsal" && s !== "imported")).map(s => <option key={s} value={s}>{w(s)}</option>)}
          </select>
        </label>
      </div>
      <div className="oc-search">
        <input aria-label={w("symbol")} placeholder={w("symbol")} autoComplete="off" spellCheck={false}
          value={symbol} onChange={e => setSymbol(e.target.value)} maxLength={16} />
        <label><IconSearch size={16} /><input placeholder={w("lookup")} aria-label={w("lookup")} autoComplete="off"
          spellCheck={false} value={id} onChange={e => setId(e.target.value)} maxLength={64} /></label>
        <button className="primary" type="submit"><IconAdjustmentsHorizontal size={16} />{w("filter")}</button>
        <button className="outline" type="button" onClick={() => { change({}); setId(""); setSymbol(""); }}>{w("clear")}</button>
      </div>
    </form>
    <div className="oc-tabs">{views.map(v => <button key={v} aria-pressed={(filters.view ?? "all") === v}
      onClick={() => choose("view", v)}>{w(v)}</button>)}</div>
    <ExecutionReport owner={owner} filters={filters} stale={stale} />
    {stale && <p role="alert" className="down">{w("stale")}</p>}
    {!data ? !stale && <Loading /> : <div ref={region} tabIndex={-1} className={"oc-layout" + (selected && item ? " is-focused" : "")}>
      <section className="panel oc-list">
        <div className="oc-head"><span>{w("recent")}</span><span>{t("成交 / 委托量", "Filled / Ordered")}</span>
          <span>{connectionText(t)("updated")}</span></div>
        {rows.map(r => <OrderRow key={rowKey(r)} row={r} current={r === item && (!compact || !!selected)}
          select={button => { opener.current = button; select(rowKey(r)); }} />)}
        {!rows.length && <p className="empty">{w("noRecords")}</p>}
        {(pages.length > 0 || data.before) && <div className="oc-pages">
          <button className="outline" disabled={!pages.length} onClick={() => resetPage(pages.slice(0, -1))}>
            <IconChevronLeft size={16} />{t("上一页", "Newer")}</button>
          <span>{pages.length + 1}</span>
          <button className="outline" disabled={!data.before} onClick={() => data.before && resetPage([...pages, data.before])}>
            {t("下一页", "Older")}<IconChevronRight size={16} /></button>
        </div>}
      </section>
      {item && <OrderTimeline key={rowKey(item)} owner={owner} item={item} stale={stale} back={() => select("")}
        pin={pin} />}
    </div>}
  </section>;
}

export default function OrderCenter() {
  const [params] = useSearchParams();
  return <Protected>{wallet => <ModeRoute><Center key={wallet.user.id + params.toString()} owner={wallet.user.id} /></ModeRoute>}</Protected>;
}
