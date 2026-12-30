import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { useExchange } from "./data";
import { useSessionMutation } from "./sessionMutation";
import { Dialog } from "./Dialog";
import { validAmount } from "./estimate";
import { amount, pairName, utc } from "./format";
import { eventLabel, productLabel, sideLabel, useT } from "./language";
import { fillText } from "./locales/fillChannels";
import type { CopyPlan, EventKind, Side } from "./types";
import { Loading } from "./ui";

const base = "/exchange/fill-channels";
type Channel = {
  id: string; alias: string; mine: boolean; symbol: string;
  product: "spot" | "futures"; started_at: number; active: boolean;
};
type Cursor = [number, string];
type Listing = {
  items: Channel[]; mine: Channel | null; next: Cursor | null;
  limits: { max_age: number; budget: number; positions: number };
};
type Signal = { kind: EventKind; side: Side; occurred_at: number; price: string };
const key = (owner: string) => ["exchange", "portfolio", "fill-channels", owner];

function Share({ owner, active, close }: { owner: string; active?: Channel; close: () => void }) {
  const t = useT(), w = fillText(t);
  const client = useQueryClient();
  const { snapshot, unavailable } = useExchange();
  const [product, setProduct] = useState<Channel["product"]>("spot");
  const [symbol, setSymbol] = useState(snapshot?.markets[0]?.symbol ?? "");
  const [consent, setConsent] = useState(false);
  const [request, setRequest] = useState(() => crypto.randomUUID());
  const change = useSessionMutation({
    mutationFn: async () => active
      ? api.delete(base + "/" + active.id, { timeout: 10000 })
      : api.post(base, { owner, product, symbol, request_id: request, consent }, { timeout: 10000 }),
    onSettled: () => client.invalidateQueries({ queryKey: key(owner) }),
    onSuccess: close,
  });
  const blocked = change.isPending || (!active && (!consent || !symbol || unavailable));
  return <Dialog title={active ? w("revoke") : w("publish")} busy={change.isPending} close={close}>
    <form className="money-form" onSubmit={e => { e.preventDefault(); if (!blocked) change.mutate(); }}>
      {active ? <>
        <strong>{active.alias} · {active.symbol} · {t(...productLabel[active.product])}</strong>
        <p>{w("revokeText")}</p>
      </> : <>
        <label className="form-row">{t("品种", "Market")}
          <select value={symbol} disabled={change.isPending} onChange={e => { setSymbol(e.target.value); setConsent(false); setRequest(crypto.randomUUID()); }}>
            {snapshot?.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
          </select>
        </label>
        <label className="form-row">{t("交易产品", "Product")}
          <select value={product} disabled={change.isPending} onChange={e => { setProduct(e.target.value as Channel["product"]); setConsent(false); setRequest(crypto.randomUUID()); }}>
            {(["spot", "futures"] as const).map(p => <option key={p} value={p}>{t(...productLabel[p])}</option>)}
          </select>
        </label>
        <p>{w("scope")}</p>
        <label className="mirror"><input type="checkbox" disabled={change.isPending} checked={consent}
          onChange={e => setConsent(e.target.checked)} />{w("scopeAck")}</label>
      </>}
      {change.isError && <p className="down" role="alert">{w("unavailable")}</p>}
      <button className="primary" type="submit" disabled={blocked}>
        {active ? t("确认停止公开", "Confirm withdrawal") : t("确认公开", "Confirm sharing")}
      </button>
    </form>
  </Dialog>;
}

function Follow({ owner, channel, max, close }: { owner: string; channel: Channel; max: number; close: (started?: boolean) => void }) {
  const t = useT(), w = fillText(t);
  const { snapshot, portfolio, stale, unavailable, busy, actionError, run } = useExchange();
  const info = useQuery({
    queryKey: [...key(owner), "signals", channel.id],
    queryFn: async ({ signal }) => (await api.get<Channel & { signals: Signal[] }>(
      base + "/" + channel.id, { signal, timeout: 10000 })).data,
    refetchInterval: 10000, retry: false, gcTime: 0,
  });
  const [budget, setBudget] = useState("");
  const [fixed, setFixed] = useState("");
  const [stop, setStop] = useState("10");
  const [slip, setSlip] = useState("0.5");
  const [leverage, setLeverage] = useState(1);
  const [failed, setFailed] = useState(false);
  const cash = portfolio?.risk?.spendable ?? portfolio?.available ?? "0";
  const limit = Decimal.min(max, cash);
  const open = snapshot?.markets.find(r => r.symbol === channel.symbol)?.open;
  const validBudget = validAmount(budget) && new Decimal(budget).gte(10) && limit.gte(budget);
  const validStop = validAmount(stop) && Number(stop) >= 1 && Number(stop) <= 50;
  const validCap = validAmount(fixed) && Number(fixed) >= 1 && validBudget && new Decimal(fixed).lte(budget);
  const validSlip = validAmount(slip) && Number(slip) >= 0.1 && Number(slip) <= 3;
  const locked = busy || unavailable || stale || !open || !info.data?.active || info.isError || portfolio?.user.id !== owner;
  const allowed = !locked && validBudget && validStop && validCap && validSlip;
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!snapshot || !allowed) return;
    const outcome = await run({ action: "fill_copy", id: channel.id, quoted_at: snapshot.time, budget,
      fixed, slippage_pct: slip, stop_pct: stop, leverage });
    if (outcome === "rejected") setFailed(true);
    else close(outcome === "confirmed");
  }
  function field(name: string, value: string, change: (v: string) => void, placeholder: string, unit: string, valid: boolean) {
    return <label className="input-row">
      <span>{name}</span>
      <input inputMode="decimal" autoComplete="off" value={value} placeholder={placeholder} maxLength={16}
        aria-invalid={!!value && !valid} onChange={e => change(e.target.value.trim())} disabled={busy} />
      <span>{unit}</span>
    </label>;
  }
  return <Dialog title={w("title") + " · " + channel.alias} busy={busy} close={close}>
    <form className="money-form" onSubmit={submit}>
      <strong>{channel.symbol} · {t(...productLabel[channel.product])}</strong>
      {info.isError ? <p className="down" role="alert">{w("unavailable")}</p> : !info.data ? <Loading /> :
        <details className="channel-feed">
          <summary>{w("sample")} ({info.data.signals.length})</summary>
          <p>{w("sampleScope")}</p>
          {info.data.signals.length ? info.data.signals.map((s, i) => <p key={i}>
            {utc(s.occurred_at, true)} · {t(...eventLabel[s.kind])} · {t(...sideLabel[s.side])} · {amount(s.price)}
          </p>) : <p>{w("waiting")}</p>}
        </details>}
      <p>{w("future")}</p>
      <p>{t("交易可用", "Trading")} · {amount(cash)} USDT</p>
      {field(t("跟单预算", "Copy budget"), budget, setBudget, "10 – " + max, "USDT", validBudget)}
      {field(w("cap"), fixed, setFixed, "≥ 1", "USDT", validCap)}
      {channel.product === "futures" && <label className="form-row">{w("level")}
        <select value={leverage} disabled={busy} onChange={e => setLeverage(Number(e.target.value))}>
          {[1, 2, 3, 5].map(n => <option value={n} key={n}>{n}×</option>)}
        </select>
      </label>}
      {field(w("limit"), slip, setSlip, "0.1 – 3", "%", validSlip)}
      {field(w("stop"), stop, setStop, "1 – 50", "%", validStop)}
      {validBudget && validStop && <div className="form-row">{w("estimated")}
        <b>{amount(new Decimal(budget).mul(stop).div(100).toFixed())} USDT</b>
      </div>}
      <p>{channel.product === "futures" ? w("contract") : w("spot")} {w("exits")}</p>
      {(!open || stale) && <p className="down" role="status">{t("暂无可用报价。", "Quote unavailable.")}</p>}
      {failed && <p className="down" role="alert">{actionError || w("unavailable")}</p>}
      <button className="primary" disabled={!allowed}>{w("confirm")}</button>
    </form>
  </Dialog>;
}

export function FillChannels({ owner, plans }: { owner: string; plans: CopyPlan[] }) {
  const t = useT(), w = fillText(t);
  const { snapshot } = useExchange();
  const [, setParams] = useSearchParams();
  const [filter, setFilter] = useState("");
  const [cursor, setCursor] = useState<Cursor>();
  const [selected, select] = useState<Channel>();
  const [sharing, setSharing] = useState<{ active?: Channel }>();
  const list = useQuery({
    queryKey: [...key(owner), filter, cursor],
    queryFn: async ({ signal }) => (await api.get<Listing>(base, { signal, timeout: 10000,
      params: { before_at: cursor?.[0], before_id: cursor?.[1], symbol: filter || undefined },
    })).data,
    refetchInterval: 15000, retry: false, gcTime: 0,
  });
  const mine = list.data?.mine;
  const rows = list.data?.items.filter(row => !row.mine);
  return <>
    <p>{w("intro")}</p>
    <div className="channel-bar">
      <select aria-label={t("品种", "Market")} value={filter} onChange={e => { setFilter(e.target.value); setCursor(undefined); }}>
        <option value="">{w("all")}</option>
        {snapshot?.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
      </select>
      {mine && <span>{w("mine")} · {mine.alias} · {mine.symbol} · {t(...productLabel[mine.product])}</span>}
      {list.data && <button className="outline" onClick={() => setSharing({ active: mine ?? undefined })}>
        {mine ? w("revoke") : w("publish")}
      </button>}
    </div>
    {list.isError && <p role="alert">{w("unavailable")}</p>}
    {!list.data ? <Loading retry={list.isError ? () => void list.refetch() : undefined} /> :
      !rows?.length ? <div className="empty">{w("empty")}</div> : <div className="demo-grid">{rows.map(r =>
        <article className="panel" key={r.id}>
          <h2>{r.alias}</h2>
          <p>{r.symbol} · {t(...productLabel[r.product])}</p>
          <p className="leader-pos">{t("开始时间", "Started")} · {utc(r.started_at, true)} UTC</p>
          {plans.some(p => p.leader === r.id) ? <Link className="outline" to="/copy-trading?tab=mine">{w("active")}</Link> :
            <button className="primary" onClick={() => select(r)}>{w("details")}</button>}
        </article>
      )}</div>}
    <div className="channel-bar">
      {cursor && <button className="outline" onClick={() => setCursor(undefined)}>{t("返回最新", "Back to latest")}</button>}
      {list.data?.next && <button className="outline" onClick={() => setCursor(list.data?.next ?? undefined)}>{t("下一页", "Next")}</button>}
    </div>
    {sharing && <Share key={sharing.active?.id ?? "new"} owner={owner} active={sharing.active} close={() => setSharing(undefined)} />}
    {selected && list.data && <Follow owner={owner} channel={selected} key={selected.id} max={list.data.limits.budget} close={started => {
      select(undefined);
      if (started) setParams({ tab: "mine" });
    }} />}
  </>;
}
