import { useEffect, useRef, useState } from "react";
import Decimal from "decimal.js";
import { Link } from "react-router-dom";
import { conforms, orderValue, resting } from "./connectionOrders";
import { sideLabel, useT } from "./language";
import { liveText } from "./locales/venues";
import "./venue-native.css";
import { active, type Account, type Confirm, type Instruction, type Instrument, type LiveOrder, type NativeLinks } from "./venueModel";

const kinds = ["regular", "take_profit", "stop_loss", "trigger", "oco"] as const;
type Draft = {
  kind: typeof kinds[number]; trigger: string; direction: "above" | "below"; stop_trigger: string; stop_price: string;
};
export const initialDraft: Draft = { kind: "regular", trigger: "", direction: "above", stop_trigger: "", stop_price: "" };

export function instruction(draft: Draft): Instruction | undefined {
  const { kind, trigger, direction, stop_price, stop_trigger } = draft;
  if (kind === "regular") return;
  if (kind === "trigger") return { kind, trigger, direction };
  if (kind === "oco") return { kind, trigger, stop_trigger, stop_price };
  return { kind, trigger };
}

function level(i: Instrument, price: string) {
  if (!i.mark_price || !orderValue(price, "1")) return false;
  const mark = new Decimal(i.mark_price);
  return new Decimal(price).mod(i.tick).isZero() && new Decimal(price).minus(mark).abs().lte(mark.times("0.05"));
}

function validSpot(i: Instrument, price: string, quantity: string) {
  return level(i, price) && conforms(price, quantity, { ...i, min_notional: i.min_notional || "0" });
}

export function reservation(i: Instrument, side: "BUY" | "SELL", price: string, quantity: string, native?: Instruction) {
  const amount = orderValue(price, quantity, i.contract_size);
  if (!amount || !native) return amount;
  if (i.product !== "spot" || !i.native?.includes(native.kind) || !i.mark_price || !level(i, native.trigger)) return null;
  const mark = new Decimal(i.mark_price);
  const above = native.kind === "trigger" ? native.direction === "above" : (side === "SELL") === (native.kind !== "stop_loss");
  const meets = (value: string, higher: boolean) => higher ? new Decimal(value).gt(mark) : new Decimal(value).lt(mark);
  if (!meets(native.trigger, above)) return null;
  if (native.kind !== "oco") return amount;
  if (!level(i, native.stop_trigger) || !meets(native.stop_trigger, !above) ||
    !validSpot(i, native.stop_price, quantity) || !meets(native.stop_price, !above) || !meets(price, above)) return null;
  return Decimal.max(amount, orderValue(native.stop_price, quantity)!).toFixed();
}

export function NativeFields({ instrument, draft, change }: {
  instrument: Instrument; draft: Draft; change: (d: Draft) => void;
}) {
  const w = liveText(useT());
  const available = (kind: Draft["kind"]) => kind === "regular" ||
    instrument.product === "spot" && !!instrument.native?.includes(kind);
  return <>
    <label>{w("instruction")}
      <select value={draft.kind} onChange={e => change({ ...initialDraft, kind: e.target.value as Draft["kind"] })}>
        {kinds.map(kind => <option key={kind} value={kind} disabled={!available(kind)}>{w(kind)}</option>)}
      </select>
    </label>
    {draft.kind !== "regular" && <label>{w(draft.kind === "oco" ? "tpTrigger" : "triggerPrice")}
      <input inputMode="decimal" value={draft.trigger} onChange={e => change({ ...draft, trigger: e.target.value })} />
    </label>}
    {draft.kind === "trigger" && <label>{w("direction")}
      <select value={draft.direction} onChange={e => change({ ...draft, direction: e.target.value as Draft["direction"] })}>
        <option value="above">{w("above")}</option><option value="below">{w("below")}</option>
      </select></label>}
    {draft.kind === "oco" && <>
      <label>{w("slTrigger")}<input inputMode="decimal" value={draft.stop_trigger}
        onChange={e => change({ ...draft, stop_trigger: e.target.value })} /></label>
      <label>{w("slLimit")}<input inputMode="decimal" value={draft.stop_price}
        onChange={e => change({ ...draft, stop_price: e.target.value })} /></label>
    </>}
  </>;
}

type Summary = NativeLinks & { native?: Instruction | null };
export function NativeSummary({ order, compact = false }: { order: Summary; compact?: boolean }) {
  const w = liveText(useT()), n = order.native;
  return <>
    {n && <div className="native-summary">
      <strong>{w(n.kind)}{order.member && " · " + w(order.member)}</strong>
      {n.kind === "trigger" && <span>{w(n.direction)}</span>}
      {!compact && <>
        <span>{w(n.kind === "oco" ? "tpTrigger" : "triggerPrice")} · {n.trigger}</span>
        {n.kind === "oco" && <>
          <span>{w("slTrigger")} · {n.stop_trigger}</span><span>{w("slLimit")} · {n.stop_price}</span>
        </>}
        {order.group_id && <span>{w("group")} · <code>{order.group_id}</code></span>}
        {order.peer && <Link className="gold" to={"/order-center?environment=live&q=" + encodeURIComponent(order.peer)}>
          {w("peer")} · {order.peer.slice(0, 8)} ↗</Link>}
      </>}
    </div>}
    {order.pending && <span className="gold">{w("unverifiedChange")} {order.pending.quantity} × {order.pending.price}</span>}
    {order.amended && !order.pending && <span>{w("changedTerms")}</span>}
  </>;
}

function market(a: Account, o: LiveOrder) {
  return a.instruments.find(i => i.product === "spot" && i.symbol === o.symbol && i.margin_mode === "cash");
}

export function canAmend(a: Account, o: LiveOrder) {
  const i = market(a, o);
  return !!(active(a) && i?.native?.some(f => f === "amend_quantity" || f === "amend_price") &&
    o.product === "spot" && o.revision && !o.plan_id && !o.native && !o.pending && resting(o) && o.venue_order_id);
}

export function AmendForm({ account, order, disabled, close, confirm }: {
  account: Account; order: LiveOrder; disabled: boolean; close: () => void; confirm: Confirm;
}) {
  const t = useT(), w = liveText(t);
  const [price, setPrice] = useState(order.price), [quantity, setQuantity] = useState(order.quantity);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => { form.current?.scrollIntoView?.({ block: "nearest" }); }, []);
  const i = market(account, order);
  const enabled = !disabled && canAmend(account, order) &&
    account.orders.some(o => o.request_id === order.request_id && o.revision === order.revision && resting(o));
  const size = i?.native?.includes("amend_quantity"), reprice = i?.native?.includes("amend_price");
  const value = orderValue(price, quantity);
  const reserved = order.reserved_notional ?? orderValue(order.price, order.quantity);
  const changed = price !== order.price || quantity !== order.quantity;
  const valid = value && i && validSpot(i, price, quantity) && new Decimal(quantity).gt(order.filled ?? "0") &&
    new Decimal(quantity).lte(order.quantity) && new Decimal(value).lte(account.max_order) &&
    (size || new Decimal(quantity).eq(order.quantity)) && (reprice || new Decimal(price).eq(order.price)) &&
    (!new Decimal(quantity).eq(order.quantity) || !new Decimal(price).eq(order.price)) &&
    !!reserved && new Decimal(value).lte(reserved);
  return <form className="live-ticket amend-ticket" ref={form} autoComplete="off" onSubmit={e => {
    e.preventDefault();
    if (!enabled || !valid || !order.revision) return;
    confirm({ kind: "amend", order, revision: order.revision, quantity, price, request_id: crypto.randomUUID() });
  }}>
    <div className="live-line">
      <b>{w("editOrder")} · {order.symbol} · {t(...sideLabel[order.side])} #{order.venue_order_id}</b>
      <button className="outline" type="button" onClick={close}>{w("closeEdit")}</button>
    </div>
    <p>{w("amendHelp")} {size && !reprice && w("reduceQty")}</p>
    {reserved && <span>{w("reserved")} · <b>{new Decimal(reserved).toFixed()} USDT</b></span>}
    <fieldset disabled={!enabled}>
      <label>{w("newTotal")}<input inputMode="decimal" value={quantity} disabled={!size} onChange={e => setQuantity(e.target.value)} /></label>
      <label>{w("newPrice")}<input inputMode="decimal" value={price} disabled={!reprice} onChange={e => setPrice(e.target.value)} /></label>
      <label>{w("filledQty")}<b>{order.filled ?? "—"}</b></label>
    </fieldset>
    {!enabled && <p className="gold">{w("changed")}</p>}
    {changed && !valid && <p role="alert" className="down">{w("invalid")}</p>}
    <div className="live-line"><b>{value ?? "—"} USDT</b>
      <button className="live-danger" disabled={!enabled || !valid}>{w("amend")}</button>
    </div>
  </form>;
}
