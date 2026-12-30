import { useSiteText } from "./TrialProvider";
import { useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useIsMutating, useQuery, useQueryClient } from "@tanstack/react-query";
import { IconArrowDownRight, IconArrowUpRight, IconBell, IconChevronDown, IconRefresh, IconTrash } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { useExchange } from "./data";
import { validAmount } from "./estimate";
import { currentQuote } from "./marketSnapshot";
import { fmt, pairName } from "./format";
import { errorCode, localError, useT } from "./language";
import {
  emptyDraft, fromPercentage, fromTarget, matchesAlert, type AlertInput, type Direction, type PriceAlert,
} from "./priceAlertDraft";
import { useSessionMutation } from "./sessionMutation";
import { AssetIcon, Change, Closed, Loading, Quote } from "./ui";
import type { Market, Portfolio } from "./types";
import "./messages.css";
import "./priceAlerts.css";

const walletKey = ["exchange", "portfolio"];
const endpoint = "/exchange/alerts";
type Pair = { market: Market; owner: string };
type Selector = { markets: Market[]; choose: (symbol: string) => void };
type ChangeAlert = AlertInput | { id: string };

function useAlerts(owner: string) {
  const client = useQueryClient();
  const { portfolio, awaiting, hidden, offline, walletFailed } = useExchange();
  const inbox = portfolio?.inbox;
  const active = portfolio?.user.id === owner && !offline && !hidden;
  // Counts have no revision. A resumed page must not reuse a suspended
  // response, even when another device replaced one alert with another.
  const epoch = useMemo(() => crypto.randomUUID(), [awaiting]);
  const triggered = inbox?.kind?.startsWith("PRICE_") ? inbox.latest_id : undefined;
  const sessionKey = [...walletKey, "alerts", owner, epoch];
  const query = useQuery({
    queryKey: [...sessionKey, inbox?.alerts, triggered],
    queryFn: async ({ signal }) => (await api.get<PriceAlert[]>(endpoint, { signal, timeout: 10000 })).data,
    // The portfolio notification may follow the refreshed list. Preserve its
    // rows (read-only) while reconciling the count, never across a resume or login.
    placeholderData: (previous, prior) =>
      sessionKey.every((part, i) => prior?.queryKey[i] === part) ? previous : undefined,
    enabled: active, gcTime: 0, refetchInterval: 15_000,
    refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const writes = { predicate: (mutation: { meta?: Record<string, unknown> }) => mutation.meta?.alertsOwner === owner };
  const busy = useIsMutating(writes) > 0;
  const ready = active && !walletFailed && query.isSuccess && !query.isFetching && !query.isPlaceholderData;
  const change = useSessionMutation({
    meta: { alertsOwner: owner },
    mutationFn: async (body: ChangeAlert) => {
      if (document.hidden || client.getQueryData<Portfolio>(walletKey)?.user.id !== owner)
        throw new Error("Session unavailable");
      if ("id" in body) await api.delete(endpoint + "/" + encodeURIComponent(body.id), { timeout: 10000 });
      else await api.post(endpoint, body, { timeout: 10000 });
    },
    onSettled: () => Promise.all([
      client.invalidateQueries({ queryKey: walletKey, exact: true }),
      client.invalidateQueries({ queryKey: [...walletKey, "alerts", owner] }),
    ]),
  });
  const pending = busy || change.isPending;
  const uncertain = change.isError && !errorCode(change.error);
  const locked = !ready || pending || uncertain;
  function submit(input: ChangeAlert, onSuccess?: () => void) {
    // Cover same-turn double taps and a pending mutation on a different view.
    if (!locked && !client.isMutating(writes)) change.mutate(input, { onSuccess });
  }
  async function refresh() {
    if (!active || pending || query.isFetching) return;
    const result = await query.refetch();
    if (result.isSuccess) change.reset();
  }
  return { query, alerts: query.data ?? [], active, change, uncertain, locked, pending, submit, refresh };
}

type AlertView = { selector?: Selector; state: ReturnType<typeof useAlerts> };
function AlertForm({ market, selector, state }: AlertView & { market: Market }) {
  const site = useSiteText();
  const t = useT();
  const id = useId();
  const { stale } = useExchange();
  const [direction, setDirection] = useState<Direction>("above");
  const [draft, setDraft] = useState(emptyDraft);
  const { alerts, change, uncertain, locked, pending, submit } = state;
  const live = !stale && currentQuote(market) && validAmount(market.price);
  const target = draft[direction];
  const body = { symbol: market.symbol, direction, target };
  const error = !live ? t("等待可用报价", "Waiting for a live quote") :
    alerts.length >= 30 ? t("最多设置 30 条提醒", "Limit of 30 active alerts") :
    draft.percent && !target ? t("请输入有效的涨跌幅。", "Enter a valid percentage.") :
    target && !validAmount(target, market.precision) ? t("请检查价格和小数位数。", "Check the price and decimal places.") :
    target && direction === "above" && new Decimal(target).lte(market.price) ? t("目标价需高于现价。", "Target must be above the current price.") :
    target && direction === "below" && new Decimal(target).gte(market.price) ? t("目标价需低于现价。", "Target must be below the current price.") :
    target && alerts.some(a => matchesAlert(a, body)) ? t("该价格提醒已存在。", "This alert is already active.") : "";
  function edit(next: typeof draft) {
    if (!uncertain) change.reset();
    setDraft(next);
  }
  return <form className="alert-form" onSubmit={e => {
      e.preventDefault();
      e.stopPropagation();
      if (target && !error) submit(body, () => {
        // Keep the opposite price available for an explicit second confirmation.
        const other = direction === "above" ? "below" : "above";
        setDraft(draft[other] ? { ...draft, [direction]: "", percent: "" } : emptyDraft);
      });
    }}>
      <fieldset disabled={pending}>
        <div className="alert-pair">
          <AssetIcon market={market} size={26} />
          {selector ? <select aria-label={t("交易对", "Pair")} value={market.symbol} onChange={e => selector.choose(e.target.value)}>
            {selector.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
          </select> : <b>{pairName(market)}</b>}
          <Closed market={market} />
        </div>
        <div className="alert-quote">
          <b><Quote market={market} /> <small>{market.quote}</small></b><Change market={market} />
        </div>
        <div className="money-switch alert-bounds">
          {(["above", "below"] as const).map(side => {
            const above = side === "above";
            const label = above ? t("涨至", "Rises to") : t("跌至", "Falls to");
            const Icon = above ? IconArrowUpRight : IconArrowDownRight;
            return <button key={side} type="button" aria-pressed={direction === side} aria-label={label}
              aria-describedby={id + side} onClick={() => { setDirection(side); if (!uncertain) change.reset(); }}>
              <span><Icon size={16} /> {label}</span>
              <b id={id + side}>{validAmount(draft[side], market.precision) ? fmt(draft[side], market.precision) : "—"}</b>
            </button>;
          })}
        </div>
        <label className="input-row"><span>{t("目标价", "Target price")}</span>
          <input inputMode="decimal" autoComplete="off" maxLength={16} value={target} aria-label={t("目标价", "Target price")}
            placeholder={fmt("0", market.precision)} onChange={e => edit(fromTarget(market, direction, e.target.value.trim()))} />
          <span>{market.quote}</span>
        </label>
        <div className="alert-offset">
          <label className="input-row"><span>{t("涨跌幅", "Price move")}</span>
            <input inputMode="decimal" autoComplete="off" maxLength={16} value={draft.percent}
              aria-label={t("涨跌幅", "Price move")} placeholder="0" onChange={e => edit(fromPercentage(market, e.target.value.trim()))} />
            <span>%</span>
          </label>
          <div className="percentages">{[1, 3, 5].map(percent =>
            <button type="button" key={percent} disabled={!live} onClick={() => edit(fromPercentage(market, String(percent)))}>
              {direction === "above" ? "+" : "−"}{percent}%
            </button>)}</div>
        </div>
        {draft.base && draft.base !== market.price &&
          <p>{t("计算基准价", "Reference price")} {fmt(draft.base, market.precision)} {market.quote}</p>}
        {error && <p role="alert" className="down">{error}</p>}
        <button type="submit" className="primary" disabled={!target || !!error || locked}>{t("创建提醒", "Create alert")}</button>
        {change.isSuccess && "target" in change.variables && change.variables.symbol === market.symbol &&
          <span className="up" role="status">{t("提醒已创建", "Alert created")}</span>}
        <p>{t("仅创建所选方向的提醒，另一方向需单独确认。", "Only the selected side is saved. Confirm the other side separately.")}
          {" "}{site?.("monitor") ?? t("本机服务运行时监测行情。达到目标后发送一次站内消息，不会下单。",
            "The local service checks prices while running. Each alert sends one inbox message and never places an order.")}</p>
      </fieldset>
    </form>;
}

function Watching({ market, selector, state }: AlertView & { market?: Market }) {
  const t = useT();
  const { query, active, alerts, pending, change, uncertain, locked, refresh, submit } = state;
  const watching = selector ? alerts : alerts.filter(a => a.symbol === market?.symbol);
  return <>
    <h3>
      {selector ? t("监测中", "Watching") : t("当前交易对", "Current pair") + (query.data ? " · " + watching.length : "")}
      <span>{t("账户", "Account")} {query.data ? alerts.length : "—"} / 30</span>
      <button type="button" className="icon-button" aria-label={t("刷新提醒", "Refresh alerts")}
        disabled={!active || pending || query.isFetching || query.isPaused} onClick={() => void refresh()}><IconRefresh size={17} /></button>
    </h3>
    {change.error && <p role="alert" className="down">{uncertain ?
      t("无法确认操作结果，请先刷新提醒并核对消息。", "Result unconfirmed. Refresh alerts and check your inbox first.") :
      localError(change.error, t)}</p>}
    {query.isError || !query.data ? <Loading retry={query.isError ? () => void refresh() : undefined} /> :
      !watching.length ? <p>{t("暂无价格提醒", "No active alerts")}</p> : watching.map(a => {
        const item = selector ? selector.markets.find(m => m.symbol === a.symbol) : market;
        const pair = item ? pairName(item) : a.symbol;
        const price = (a.direction === "above" ? "≥ " : "≤ ") + fmt(a.target, item?.precision ?? 6);
        return <div key={a.id} className="active-alert">
          {selector ? <button type="button" onClick={() => selector.choose(a.symbol)}>
            {item && <AssetIcon market={item} size={20} />}{pair}
          </button> : <span>{pair}</span>}
          <b className={a.direction === "above" ? "up" : "down"}>{price}</b>
          <button type="button" className="icon-button" disabled={locked} onClick={() => submit({ id: a.id })}
            aria-label={t("删除提醒", "Delete alert") + " " + pair + " " + price}><IconTrash size={17} /></button>
        </div>;
      })}
  </>;
}

export function PriceAlerts({ market, owner, selector }: { owner: string; market?: Market; selector?: Selector }) {
  const { marketFailed, refresh } = useExchange();
  const state = useAlerts(owner);
  return <>
    {market ? <AlertForm key={market.symbol} market={market} selector={selector} state={state} /> :
      <Loading retry={marketFailed ? refresh : undefined} />}
    <Watching market={market} selector={selector} state={state} />
  </>;
}

function QuickPanel({ market, owner }: Pair) {
  const t = useT();
  const id = useId();
  const [expanded, setExpanded] = useState(false);
  return <section className="panel inbox-alerts quick-price-alert">
    <button type="button" aria-expanded={expanded} aria-controls={id} onClick={() => setExpanded(!expanded)}>
      <IconBell size={18} />{t("价格提醒", "Price alerts")}<IconChevronDown size={18} />
    </button>
    <div id={id} hidden={!expanded}>
      {expanded && <PriceAlerts market={market} owner={owner} />}
      <Link className="gold" to={"/messages?symbol=" + encodeURIComponent(market.symbol)}>{t("全部提醒", "All alerts")}</Link>
    </div>
  </section>;
}

export function QuickPriceAlert({ market, owner }: Pair) {
  const { portfolio } = useExchange();
  return owner && portfolio?.user.id === owner ?
    <QuickPanel key={owner + ":" + market.symbol} market={market} owner={owner} /> : null;
}
