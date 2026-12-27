import { useEffect, useState } from "react";
import Decimal from "decimal.js";
import { Table } from "./Wallet";
import { sideLabel, useT } from "./language";
import { liveText } from "./locales/venues";
import { automationText } from "./locales/automation";
import { connectionText } from "./locales/connections";
import { awaiting, orderValue, asset, resting } from "./connectionOrders";
import { active, instrumentId, reducibleQuantity, tradingInstruments,
  type Account, type Instrument, type Confirm, type LiveOrder, type Source } from "./venueModel";
import { AmendForm, canAmend, initialDraft, instruction, NativeFields, NativeSummary, reservation } from "./VenueNative";
import { time } from "./VenueOverview";
import { executionReason } from "./executionReason";
import { diagnosticText } from "./locales/diagnostics";

type Props = { account: Account; disabled: boolean; confirm: Confirm; room?: string };

function Ticket({ account: a, instrument: i, disabled, confirm, room }: Props & { instrument: Instrument }) {
  const t = useT(), w = liveText(t);
  const [price, setPrice] = useState(""), [quantity, setQuantity] = useState("");
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const { symbol, product, leverage, margin_mode, position_mode, contract_size } = i;
  const swap = product === "swap";
  const forcedReduce = swap && !active(a);
  const [reduce, setReduce] = useState(forcedReduce);
  // A poll may tighten a draft, but only the trader may allow opening a position again.
  useEffect(() => { if (forcedReduce) setReduce(true); }, [forcedReduce]);
  const reduce_only = swap && (reduce || forcedReduce);
  const unit = swap ? w("contracts") : asset(symbol);
  const restricted = swap && a.positions.some(p => !p.margin_ratio || new Decimal(p.margin_ratio).lte("1.2"));
  const [draft, setDraft] = useState(initialDraft);
  const native = instruction(draft);
  const value = reservation(i, side, price, quantity, native);
  const plainValue = orderValue(price, quantity, contract_size);
  const valid = value !== null && new Decimal(price).mod(i.tick).isZero() &&
    new Decimal(quantity).mod(i.step).isZero() && new Decimal(quantity).gte(i.minimum) &&
    (!i.min_notional || new Decimal(plainValue!).gte(i.min_notional)) && new Decimal(value).lte(a.max_order) &&
    (reduce_only ? new Decimal(reducibleQuantity(a, { symbol, margin_mode, side })).gte(quantity) :
      active(a) && !restricted && (room == null || new Decimal(value).lte(room)) && !!i.mark_price &&
        new Decimal(price).minus(i.mark_price).abs().lte(new Decimal(i.mark_price).times("0.05"))
        && (!swap || new Decimal(leverage).lte(a.max_leverage)));
  const allowed = a.armed && !a.halted && (active(a) || swap) && !disabled;
  return <form className="live-ticket" autoComplete="off" onSubmit={event => {
    event.preventDefault();
    if (allowed && valid) confirm({ kind: "submit", value, contractSize: contract_size, order: {
      request_id: crypto.randomUUID(), symbol, side, product, price, quantity, leverage, margin_mode, position_mode, reduce_only,
      ...(native ? { native } : {}),
    } });
  }}>
    <p>{w("mark")} {i.mark_price ?? "—"} USDT · {w("tick")} {i.tick} · {w("step")} {i.step} · {w("min")} {i.minimum}
      {i.min_notional && <> · {w("minAmount")} {i.min_notional} USDT</>}</p>
    {swap && <><p>{w("unit")} {contract_size} {asset(symbol)} · {w("net")} · {w(margin_mode)} {leverage}×</p>
      <p>{w("switch")}</p>
      {restricted && <p className="gold">{w("lowMargin")}</p>}</>}
    {!reduce_only && <p>{w("priceLimit")}</p>}
    {!reduce_only && room != null && <p>{automationText(t)("room")} · <b>{room} USDT</b></p>}
    <fieldset disabled={!allowed}>
      <label>{w("side")}<select value={side} onChange={e => setSide(e.target.value as typeof side)}>
        <option value="BUY">{t(...sideLabel.BUY)}</option><option value="SELL">{t(...sideLabel.SELL)}</option>
      </select></label>
      <label>{w(native?.kind === "oco" ? "tpLimit" : "price")}<input inputMode="decimal" value={price} onChange={e => setPrice(e.target.value)} /></label>
      <label>{w("quantity")} ({unit})<input inputMode="decimal" value={quantity} onChange={e => setQuantity(e.target.value)} /></label>
      <NativeFields instrument={i} draft={draft} change={setDraft} />
    </fieldset>
    {(!i.native?.length || native && !i.native.includes(native.kind)) && <p>{w("nativeOff")}</p>}
    {native && <p className="gold">{w("nativeHelp")} {native.kind === "oco" && w("ocoNote")}</p>}
    {swap && <label className="live-reduce"><input type="checkbox" checked={reduce_only} disabled={!allowed || !active(a)}
      onChange={e => setReduce(e.target.checked)} />{w("reduce")}</label>}
    {reduce_only && <p className="gold">{w("reduceOnly")}</p>}
    {allowed && price && quantity && !valid && <p role="alert" className="down">{w("invalid")}</p>}
    <div className="live-line"><span>{w(native?.kind === "oco" ? "maxExposure" : "amount")} · <b>{value ?? "—"} USDT</b></span>
      <button className="live-danger" disabled={!allowed || !valid}>{w("preview")}</button></div>
  </form>;
}

export function VenueOrders({ refresh, requested, ...props }: Props & {
  refresh: (id: string) => void; requested?: string | null;
}) {
  const { account: a, disabled, confirm } = props;
  const t = useT(), w = liveText(t), c = connectionText(t);
  const [market, setMarket] = useState<string | null>(requested ?? null);
  const [editing, setEditing] = useState<LiveOrder>();
  const choices = tradingInstruments(a);
  const selected = market === null ? choices[0] : choices.find(i => instrumentId(i) === market);
  useEffect(() => {
    if (market === null && selected) setMarket(instrumentId(selected));
  }, [market, selected]);
  return <>
    <section className="panel">
      <h2>{w("orders")} · GTC</h2>
      {!choices.length ? <p>{w("noInstrument")}</p> : <>
        <label>{w("instrument")}<select value={selected ? instrumentId(selected) : ""} onChange={e => setMarket(e.target.value)}>
          {!selected && <option disabled value="">{w("noInstrument")}</option>}
          {choices.map(i => <option key={instrumentId(i)} value={instrumentId(i)}>
            {i.symbol} · {w(i.product)} {i.product === "swap" && (w(i.margin_mode) + " " + i.leverage + "×")}
          </option>)}
        </select></label>
        {selected && <Ticket key={instrumentId(selected)} {...props} instrument={selected} />}
      </>}
    </section>
    <section className="panel">
      {a.orders.some(awaiting) && <p className="gold">{w("statusUnknown")}</p>}
      <Table columns={[t("时间 (UTC)", "Time (UTC)"), w("instrument"), w("side"), w("price"),
        t("成交 / 委托量", "Filled / Ordered"), t("状态", "Status"), t("操作", "Actions")]}
        rows={a.orders.map(order => ({ key: order.request_id, cells: [
          <details><summary>{time(order.created_at)}</summary>
            <p>{c("request")} · {order.request_id}</p><p>{c("client")} · {order.client_id}</p>
            <p>{c("remote")} · {order.venue_order_id ?? "—"}</p>{order.plan_id && <code>{order.plan_id}</code>}
            <NativeSummary order={order} />
          </details>,
          <div>{order.symbol} · {w(order.product)}<NativeSummary order={order} compact /></div>,
          t(...sideLabel[order.side]) + (order.reduce_only ? " · " + w("reduce") : ""),
          order.price, (order.filled ?? "—") + " / " + order.quantity,
          <strong className={awaiting(order) ? "gold" : ""}>{c(order.status)}</strong>,
          <div className="live-buttons">
            {(resting(order) || awaiting(order)) && <button className="outline" disabled={disabled}
              onClick={() => refresh(order.request_id)}>{w("checkOrder")}</button>}
            {resting(order) && !order.native && !order.plan_id && order.product === "spot" &&
              <button className="outline" disabled={disabled || !canAmend(a, order)} title={canAmend(a, order) ? undefined : w("nativeOff")}
                onClick={() => setEditing(order)}>{w("editOrder")}</button>}
            {(resting(order) || order.pending && order.status === "unknown") && <button className="outline" disabled={disabled}
              onClick={() => confirm({ kind: "cancel", order })}>{w("cancel")}</button>}
          </div>,
        ] }))} />
      {editing && <AmendForm key={editing.request_id} account={a} order={editing} disabled={disabled} confirm={confirm}
        close={() => setEditing(undefined)} />}
    </section>
  </>;
}

export function LivePlans({ account: a, sources, disabled, confirm }: Props & { sources: Source[] }) {
  const t = useT(), w = liveText(t);
  const [id, setId] = useState(""), [budget, setBudget] = useState("");
  const eligible = sources.filter(s => !a.plans.some(p => p.source_id === s.id && p.status !== "exited"));
  const source = eligible.find(s => s.id === id);
  const current = (sourceId: string) => sources.find(s => s.id === sourceId);
  const valid = !!orderValue(budget, "1") && new Decimal(budget).lte(a.max_daily);
  const ready = active(a) && a.allow_auto && !disabled;
  return <>
    <section className="panel">
      <h2>{w("plans")}</h2>
      <p>{w("planHelp")}</p>
      {!eligible.length ? <p>{w("sourceNone")}</p> : <>
        <label>{w("source")}<select disabled={!ready} value={id} onChange={e => setId(e.target.value)}>
          <option value="">{w("pick")}</option>
          {eligible.map(s => <option key={s.id} value={s.id}>{w(s.kind)} · {s.name} · {s.symbol}{s.version ? " · v" + s.version : ""}</option>)}
        </select></label>
        <label>{w("budget")}<input inputMode="decimal" autoComplete="off" value={budget}
          disabled={!ready} onChange={e => setBudget(e.target.value)} /></label>
        {budget && !valid && <p role="alert" className="down">{w("venue_limit")}</p>}
        <button className="live-danger" disabled={!ready || !source || !valid || (source.kind === "strategy" && !source.source_release)}
          onClick={() => source && confirm({ kind: "authorize", source, budget, request_id: crypto.randomUUID() })}>{w("authorize")}</button>
      </>}
    </section>
    <section className="panel"><Table columns={[w("source"), w("budget"), w("spent"), t("状态", "Status"), t("操作", "Actions")]}
      rows={a.plans.map(plan => ({ key: plan.id, cells: [
        <><details><summary>{w(plan.kind)} · {plan.symbol}</summary><code>{plan.id}</code>
          <p>{current(plan.source_id)?.name ?? plan.source_id}</p></details>
          {plan.kind === "strategy" && plan.status === "paused" && current(plan.source_id)?.source_release &&
            plan.source_release !== current(plan.source_id)?.source_release && <p className="gold">{automationText(t)("changeGrant")}</p>}</>,
        plan.budget, plan.used, <>{w(plan.status)}
          {plan.status === "paused" && plan.blocked && <div className="plan-block">
            <b>{diagnosticText(t)("diagnostics")} · {time(plan.blocked.at)} UTC</b>
            <p>{executionReason(plan.blocked.reason, plan.blocked.risks, t)}</p>
          </div>}</>,
        plan.status === "exited" ? "—" : <div className="live-buttons">
          {plan.status === "active" ? <button className="outline" disabled={disabled}
            onClick={() => confirm({ kind: "pause", plan })}>{w("pause")}</button> :
            <button className="outline" disabled={!ready || (plan.kind === "strategy" && !current(plan.source_id)?.source_release)}
              onClick={() => confirm({ kind: "resume", plan: { ...plan, version: current(plan.source_id)?.version,
                source_release: current(plan.source_id)?.source_release } })}>{w("resume")}</button>}
          <button className="outline" disabled={disabled} onClick={() => confirm({ kind: "exit", plan })}>{w("exit")}</button>
        </div>,
      ] }))} />
    </section>
  </>;
}
