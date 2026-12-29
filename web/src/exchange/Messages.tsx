import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import {
  IconArrowDownRight, IconArrowUpRight, IconBell, IconCheck, IconChecks, IconChevronLeft, IconChevronRight,
  IconClock, IconInbox, IconShieldExclamation, IconSwitchHorizontal, IconTrash,
} from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { useExchange } from "./data";
import { validAmount } from "./estimate";
import { amount, fmt, pairName, routeFor, utc } from "./format";
import { localError, productLabel, sideLabel, useT } from "./language";
import { messageTitle, showPriceAlerts, type Message } from "./messageFormat";
import { templateName } from "./strategyLabels";
import { AssetIcon, Change, Closed, Loading, Quote } from "./ui";
import { Protected } from "./Wallet";
import type { Market, Portfolio } from "./types";
import "./messages.css";

const icons = { trade: IconSwitchHorizontal, price: IconBell, risk: IconShieldExclamation, option: IconClock };
interface Inbox { items: Message[]; before: number | null; unread: number; latest_id: number }
interface AlertInput { symbol: string; direction: "above" | "below"; target: string }
interface PriceAlert extends AlertInput { id: string; created_at: number }

function MessageRow({ item: m, market, read, pending }: {
  item: Message; market?: Market; read: () => void; pending: boolean;
}) {
  const t = useT();
  const Icon = icons[m.category];
  const price = (v: string) => amount(v) + (market ? " " + market.quote : "");
  const heading = messageTitle(m.kind, t, m.origin);
  const ledger = "/wallet?tab=history&symbol=" + m.symbol +
    (m.leader ? "&section=copy&leader=" + encodeURIComponent(m.leader) : "");
  return <article className={"inbox-row" + (m.read ? "" : " unread")}>
    <span className={"inbox-icon " + m.category} aria-hidden><Icon size={19} /></span>
    <div className="inbox-content">
      <div className="inbox-title">
        <h3>{!m.read && <span aria-label={t("未读", "Unread")} role="img" />}{heading}</h3>
        <time dateTime={new Date(m.time * 1000).toISOString()}>{utc(m.time, true)} UTC</time>
      </div>
      <div className="inbox-facts">
        <Link to={routeFor(m.product, m.symbol)}>{market ? pairName(market) : m.symbol} <IconArrowUpRight size={13} /></Link>
        {m.category !== "price" && <span>{t(...productLabel[m.product])}</span>}
        {m.side && <span>{t(...sideLabel[m.side])}</span>}
        {m.leader && <span>{m.origin === "bot" ? t("交易机器人", "Trading bots")
          : m.alias || (m.template ? templateName(m.template, t) : m.leader)}</span>}
        {m.quantity && <span>{t("数量", "Size")} {amount(m.quantity)}</span>}
        {m.remaining != null && <span>{t("剩余持仓", "Remaining position")} {amount(m.remaining)}</span>}
        {m.target && <span>{t("目标价", "Target price")} {price(m.target)}</span>}
        {m.price && <span>{t("价格", "Price")} {price(m.price)}</span>}
        {m.liquidation_price && <span className="down">{t("强平价", "Liquidation price")} {price(m.liquidation_price)}</span>}
        {m.expires_at && <span>{t("到期", "Expiry")} {utc(m.expires_at, true)} UTC</span>}
      </div>
      <div className="inbox-actions">
        {m.sequence != null ? <Link to={ledger}>{t("资金流水", "Ledger")} #{m.sequence}</Link> :
          m.category !== "price" && <Link to={"/wallet?tab=" + m.product}>{t("查看持仓", "View positions")}</Link>}
        {!m.read && <button disabled={pending} onClick={read}><IconCheck size={15} />{t("标为已读", "Mark as read")}</button>}
      </div>
    </div>
  </article>;
}

const walletKey = ["exchange", "portfolio"];
const messagesKey = [...walletKey, "messages"];
const alertsKey = [...walletKey, "alerts"];

function Feed({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const { snapshot } = useExchange();
  const client = useQueryClient();
  const labels = {
    all: t("全部", "All"), trade: t("成交", "Fills"), price: t("到价", "Price"),
    risk: t("风险", "Risk"), option: t("期权", "Options"),
  };
  const [category, setCategory] = useState<keyof typeof labels>("all");
  const [unread, setUnread] = useState(false);
  const [pages, setPages] = useState<number[]>([]);
  const filters = { category, unread, before: pages[pages.length - 1] };
  const page = useQuery({
    // A late first page may still be in flight when another device reads
    // the message. Keep it out of a newer generation's cache entirely.
    queryKey: [...messagesKey, wallet.user.id, wallet.inbox?.generation, filters],
    gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Inbox>("/exchange/messages", { params: filters, signal, timeout: 10000 })).data,
  });
  const read = useSessionMutation({
    mutationFn: (body: { id: number } | { through: number }) => api.post("/exchange/messages/read", body, { timeout: 10000 }),
    onSettled: () => client.invalidateQueries({ queryKey: walletKey }),
  });
  const { data } = page;
  const before = data?.before;
  return <section className="panel inbox-feed" aria-label={t("消息列表", "Inbox")}>
    <div className="inbox-tools">
      <button aria-pressed={unread} onClick={() => { setUnread(!unread); setPages([]); }}>
        {t("仅未读", "Unread only")} · {data?.unread ?? wallet.inbox?.unread ?? 0}
      </button>
      <button disabled={!data?.unread || read.isPending} onClick={() => {
        if (data) read.mutate({ through: data.latest_id });
      }}><IconChecks size={18} />{t("全部已读", "Mark all as read")}</button>
    </div>
    <div className="category-tabs">
      {(Object.keys(labels) as (keyof typeof labels)[]).map(key =>
        <button key={key} aria-pressed={key === category} onClick={() => { setCategory(key); setPages([]); }}>
          {labels[key]}
        </button>)}
    </div>
    {category === "risk" && <p>{t("标记价与强平价相差不超过标记价的 2% 时，每笔持仓提醒一次。",
      "Each position gets one warning when the gap to liquidation is within 2% of the mark price.")}</p>}
    {category === "option" && <p>{t("到期前最后 60 秒内提醒一次，1 分钟期权在最后 15 秒提醒。",
      "One reminder in the last 60 seconds, or the last 15 seconds for one-minute options.")}</p>}
    {read.error && <p role="alert" className="down">{localError(read.error, t)}</p>}
    {page.isError || !data ? <Loading retry={page.isError ? () => void page.refetch() : undefined} /> :
      data.items.length ? data.items.map(item =>
        <MessageRow key={item.id} item={item} market={snapshot?.markets.find(m => m.symbol === item.symbol)}
          pending={read.isPending} read={() => read.mutate({ id: item.id })} />) :
        <div className="empty"><IconInbox size={40} stroke={1.4} />
          {unread ? t("暂无未读消息", "No unread messages") : t("暂无消息", "No messages yet")}
          {!unread && category === "all" && <p>{t("成交、到价、强平风险和期权到期提醒会显示在这里。",
            "Your fills, price alerts, liquidation warnings and option expiry reminders will appear here.")}</p>}
        </div>}
    {(!!before || !!pages.length) && <div className="ledger-nav">
      {!!pages.length && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
        <IconChevronLeft size={15} />{t("上一页", "Newer")}</button>}
      {!!before && <button className="outline" onClick={() => setPages([...pages, before])}>
        {t("下一页", "Older")}<IconChevronRight size={15} /></button>}
    </div>}
  </section>;
}

function AlertForm({ market, markets, choose, count }: {
  market: Market; markets: Market[]; choose: (symbol: string) => void; count: number;
}) {
  const t = useT();
  const client = useQueryClient();
  const { stale } = useExchange();
  const [direction, setDirection] = useState<AlertInput["direction"]>("above");
  const [target, setTarget] = useState("");
  const above = direction === "above";
  const add = useSessionMutation({
    mutationFn: (body: AlertInput) => api.post("/exchange/alerts", body, { timeout: 10000 }),
    onSuccess: () => setTarget(""),
    onSettled: () => client.invalidateQueries({ queryKey: walletKey }),
  });
  const error = stale || !market.open || !market.observed_at ? t("等待可用报价", "Waiting for a live quote") :
    count >= 30 ? t("最多设置 30 条提醒", "Limit of 30 active alerts") :
    target && !validAmount(target, market.precision) ? t("请检查价格和小数位数。", "Check the price and decimal places.") :
    target && above && new Decimal(target).lte(market.price) ? t("目标价需高于现价。", "Target must be above the current price.") :
    target && !above && new Decimal(target).gte(market.price) ? t("目标价需低于现价。", "Target must be below the current price.") : "";
  const change = (value: string) => { setTarget(value); add.reset(); };
  return <form className="alert-form" onSubmit={e => {
    e.preventDefault();
    if (target && !error && !add.isPending) add.mutate({ direction, target, symbol: market.symbol });
  }}>
    <fieldset disabled={add.isPending}>
      <div className="alert-pair">
        <AssetIcon market={market} size={28} />
        <select aria-label={t("交易对", "Pair")} value={market.symbol} onChange={e => choose(e.target.value)}>
          {markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
        </select>
        <Closed market={market} />
      </div>
      <div className="alert-quote">
        <b><Quote market={market} /> <small>{market.quote}</small></b><Change market={market} />
      </div>
      <div className="money-switch">
        <button type="button" aria-pressed={above} onClick={() => { setDirection("above"); add.reset(); }}>
          <IconArrowUpRight size={17} />{t("涨至", "Rises to")}</button>
        <button type="button" aria-pressed={!above} onClick={() => { setDirection("below"); add.reset(); }}>
          <IconArrowDownRight size={17} />{t("跌至", "Falls to")}</button>
      </div>
      <label className="input-row"><span>{t("目标价", "Target price")}</span>
        <input inputMode="decimal" autoComplete="off" maxLength={16} value={target} aria-label={t("目标价", "Target price")}
          placeholder={fmt("0", market.precision)} onChange={e => change(e.target.value.trim())} />
        <span>{market.quote}</span>
      </label>
      <div className="percentages">{[1, 3, 5].map(percentage =>
        <button type="button" key={percentage} disabled={!market.open || stale} onClick={() => {
          change(new Decimal(market.price).mul(100 + (above ? percentage : -percentage)).div(100)
            .toFixed(market.precision, above ? Decimal.ROUND_UP : Decimal.ROUND_DOWN));
        }}>{above ? "+" : "−"}{percentage}%</button>)}</div>
      {(error || add.error) && <p role="alert" className="down">{error || localError(add.error, t)}</p>}
      <button className="primary" disabled={!target || !!error}>{t("创建提醒", "Create alert")}</button>
      {add.isSuccess && <span className="up" role="status">{t("提醒已创建", "Alert created")}</span>}
      <p>{t("本机服务运行时监测行情。达到目标后发送一次站内消息，不会下单。",
        "The local service checks prices while running. Each alert sends one inbox message and never places an order.")}</p>
    </fieldset>
  </form>;
}

function Alerts({ wallet, symbol, choose }: { wallet: Portfolio; symbol: string | null; choose: (symbol: string) => void }) {
  const t = useT();
  const { snapshot, refresh, marketFailed } = useExchange();
  const client = useQueryClient();
  const alerts = useQuery({
    queryKey: [...alertsKey, wallet.user.id],
    queryFn: async ({ signal }) => (await api.get<PriceAlert[]>("/exchange/alerts", { signal, timeout: 10000 })).data,
    // A simultaneous create/delete in another tab can leave the active count unchanged.
    refetchInterval: 30_000,
  });
  const remove = useSessionMutation({
    mutationFn: (id: string) => api.delete("/exchange/alerts/" + encodeURIComponent(id), { timeout: 10000 }),
    onSettled: () => client.invalidateQueries({ queryKey: walletKey }),
  });
  const markets = snapshot?.markets ?? [];
  const current = markets.find(m => m.symbol === (symbol ?? "BTCUSDT")) ?? markets.find(m => m.open) ?? markets[0];
  const count = alerts.data?.length ?? wallet.inbox?.alerts ?? 0;
  return <aside className="panel inbox-alerts">
    <h2><IconBell size={19} />{t("价格提醒", "Price alerts")}</h2>
    {current ? <AlertForm key={current.symbol} market={current} markets={markets} choose={choose} count={count} /> :
      <Loading retry={marketFailed ? refresh : undefined} />}
    <h3>{t("监测中", "Watching")} <span>{count} / 30</span></h3>
    {remove.error && <p role="alert" className="down">{localError(remove.error, t)}</p>}
    {alerts.isError || !alerts.data ? <Loading retry={alerts.isError ? () => void alerts.refetch() : undefined} /> :
      !count ? <p>{t("暂无价格提醒", "No active alerts")}</p> : alerts.data.map(a => {
        const market = markets.find(m => m.symbol === a.symbol);
        const pair = market ? pairName(market) : a.symbol;
        const price = (a.direction === "above" ? "≥ " : "≤ ") + fmt(a.target, market?.precision ?? 6);
        return <div key={a.id} className="active-alert">
          <button onClick={() => choose(a.symbol)}>
            {market && <AssetIcon market={market} size={20} />}{pair}
          </button>
          <b className={a.direction === "above" ? "up" : "down"}>{price}</b>
          <button className="icon-button" disabled={remove.isPending} onClick={() => remove.mutate(a.id)}
            aria-label={t("删除提醒", "Delete alert") + " " + pair + " " + price}><IconTrash size={17} /></button>
        </div>;
      })}
  </aside>;
}

function Workspace({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const symbol = params.get("symbol");
  const showAlerts = showPriceAlerts(params);
  const client = useQueryClient();
  // Reconcile other sessions and background fills without refetching on every quote.
  const previous = useRef(wallet.inbox);
  useEffect(() => {
    const next = wallet.inbox, old = previous.current;
    previous.current = next;
    if (next?.generation === undefined && (next?.latest_id !== old?.latest_id || next?.unread !== old?.unread))
      void client.invalidateQueries({ queryKey: messagesKey });
    const triggered = next?.latest_id !== old?.latest_id && next?.kind?.startsWith("PRICE_");
    if (next?.alerts !== old?.alerts || triggered)
      void client.invalidateQueries({ queryKey: alertsKey });
  }, [wallet.inbox, client]);
  return <div className={"message-center" + (showAlerts ? " show-alerts" : "")}>
    <div className="page-top">
      <h1>{t("消息中心", "Messages")}</h1>
      <div className="money-switch">
        <button aria-pressed={!showAlerts} onClick={() => setParams(symbol ? { symbol, tab: "inbox" } : {})}>
          {t("消息列表", "Inbox")}</button>
        <button aria-pressed={showAlerts} onClick={() => setParams({ symbol: symbol || "BTCUSDT" })}>
          {t("价格提醒", "Price alerts")}</button>
      </div>
    </div>
    <div className="message-grid">
      <Feed wallet={wallet} />
      <Alerts wallet={wallet} symbol={symbol} choose={symbol => setParams({ symbol }, { replace: true })} />
    </div>
  </div>;
}

export default function Messages() {
  return <Protected>{wallet => <Workspace key={wallet.user.id} wallet={wallet} />}</Protected>;
}
