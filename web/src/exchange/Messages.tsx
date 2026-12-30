import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import {
  IconArrowUpRight, IconBell, IconCheck, IconChecks, IconChevronLeft, IconChevronRight,
  IconClock, IconInbox, IconShieldExclamation, IconSwitchHorizontal,
} from "@tabler/icons-react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { amount, pairName, routeFor, utc } from "./format";
import { localError, productLabel, sideLabel, useT } from "./language";
import { messageTitle, showPriceAlerts, type Message } from "./messageFormat";
import { templateName } from "./strategyLabels";
import { Loading } from "./ui";
import { PriceAlerts } from "./QuickPriceAlert";
import { Protected } from "./Wallet";
import type { Market, Portfolio } from "./types";
import "./messages.css";

const icons = { trade: IconSwitchHorizontal, price: IconBell, risk: IconShieldExclamation, option: IconClock };
interface Inbox { items: Message[]; before: number | null; unread: number; latest_id: number }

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

function Feed({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const { snapshot, awaiting, walletFailed, hidden } = useExchange();
  const client = useQueryClient();
  const labels = {
    all: t("全部", "All"), trade: t("成交", "Fills"), price: t("到价", "Price"),
    risk: t("风险", "Risk"), option: t("期权", "Options"),
  };
  const [category, setCategory] = useState<keyof typeof labels>("all");
  const [unread, setUnread] = useState(false);
  const [pages, setPages] = useState<number[]>([]);
  const filters = { category, unread, before: pages[pages.length - 1] };
  const queryKey = [...messagesKey, wallet.user.id, wallet.inbox?.generation, filters];
  const pending = hidden || walletFailed || awaiting(queryKey);
  const page = useQuery({
    // A late first page may still be in flight when another device reads
    // the message. Keep it out of a newer generation's cache entirely.
    queryKey, notifyOnChangeProps: pending ? "all" : undefined,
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
      <button disabled={pending || page.isError || !data?.unread || read.isPending} onClick={() => {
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
          pending={pending || read.isPending} read={() => read.mutate({ id: item.id })} />) :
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

function Alerts({ wallet, symbol, choose }: { wallet: Portfolio; symbol: string | null; choose: (symbol: string) => void }) {
  const t = useT();
  const { snapshot } = useExchange();
  const markets = snapshot?.markets ?? [];
  const current = markets.find(m => m.symbol === (symbol ?? "BTCUSDT")) ?? markets.find(m => m.open) ?? markets[0];
  return <aside className="panel inbox-alerts">
    <h2><IconBell size={19} />{t("价格提醒", "Price alerts")}</h2>
    <PriceAlerts owner={wallet.user.id} market={current} selector={{ markets, choose }} />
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
