import { useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { sideLabel, useT } from "./language";
import { connectionText } from "./locales/connections";
import { connectionError, endpoint, orderValue, asset, conforms, type Rules, venues, type Order, type Ticket, type Venue } from "./connectionOrders";

export type Intent = ({ kind: "place"; order: Ticket } | { kind: "cancel"; order: Order }) & {
  adapterKey?: string; reviewId?: string | null; host?: string;
};

export function ConnectionTicket({ venue, symbols, rules, disabled, preview, initial }: {
  symbols: string[]; rules?: Rules[]; initial?: string | null;
  venue: Venue; disabled: boolean; preview: (intent: Intent) => void;
}) {
  const t = useT(), w = connectionText(t);
  const [symbol, setSymbol] = useState(initial ?? symbols[0] ?? "");
  const [side, setSide] = useState<Ticket["side"]>("BUY");
  const [price, setPrice] = useState("");
  const [quantity, setQuantity] = useState("");
  const spec = rules?.find(r => r.symbol === symbol);
  const total = orderValue(price, quantity);
  const allowed = !!symbol && !!total && (!rules || (!!spec && conforms(price, quantity, spec)));
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!disabled && allowed) preview({ kind: "place", order: { venue, request_id: crypto.randomUUID(), symbol, side, price, quantity } });
  }
  return <form className="panel venue-ticket" onSubmit={submit} autoComplete="off">
    <h2>{w("ticket")} · GTC</h2>
    <fieldset disabled={disabled}>
      <label>{t("交易对", "Pair")}
        <select value={symbol} onChange={e => { setSymbol(e.target.value as Ticket["symbol"]); setPrice(""); setQuantity(""); }}>
          {symbols.map(id => <option key={id} value={id}>{asset(id)}/USDT</option>)}
        </select>
      </label>
      <label>{t("方向", "Side")}
        <select value={side} onChange={e => setSide(e.target.value as Ticket["side"])}>
          <option value="BUY">{t(...sideLabel.BUY)}</option>
          <option value="SELL">{t(...sideLabel.SELL)}</option>
        </select>
      </label>
      <label>{t("委托价格", "Limit price")} (USDT)
        <input required inputMode="decimal" placeholder="0.00" value={price} onChange={e => setPrice(e.target.value)} />
      </label>
      <label>{t("数量", "Size")} ({asset(symbol)})
        <input required inputMode="decimal" placeholder="0.00" value={quantity} onChange={e => setQuantity(e.target.value)} />
      </label>
    </fieldset>
    {spec && <p>{w("tick")} {spec.tick} · {w("step")} {spec.step} · {w("minimum")} {spec.minimum} {asset(symbol)}
      {Number(spec.min_notional) > 0 && <> · ≥ {spec.min_notional} USDT</>}</p>}
    <div className="venue-value"><span>{w("amount")}</span><b>{total ?? "—"} USDT</b></div>
    {price && quantity && !total && <p role="alert" className="down">{w("invalid")}</p>}
    {total && !allowed && <p role="alert" className="down">{w("rules")}</p>}
    <button className="primary" disabled={disabled || !allowed}>{w("preview")}</button>
    <p>{w("policy")}</p>
  </form>;
}

export function ConfirmOrder({ email, intent, close, done, disabled, reload }: {
  email: string; intent: Intent; close: () => void; done: (order?: Order) => void;
  disabled: boolean; reload: () => void;
}) {
  const t = useT(), w = connectionText(t);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [changed, setChanged] = useState(false);
  const { venue, request_id, symbol, side, price, quantity } = intent.order;
  const place = intent.kind === "place";
  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || disabled || changed) return;
    const form = event.currentTarget;
    const current_password = new FormData(form).get("current_password");
    (form.elements.namedItem("current_password") as HTMLInputElement).value = "";
    const token = useAuth.getState().token;
    setError("");
    setBusy(true);
    try {
      const url = endpoint + "/" + venue + "/orders";
      const result = await api.post<Order>(place ? url : url + "/" + request_id + "/cancel",
        place ? { request_id, symbol, side, price, quantity, current_password, review_id: intent.reviewId } : { current_password },
        { timeout: 20000 });
      if (token === useAuth.getState().token) done(result.data);
    } catch (err) {
      if (token !== useAuth.getState().token) return;
      const response = isAxiosError(err) ? err.response : undefined;
      const status = response?.status;
      // A lost acknowledgement may already have changed the venue. Leave
      // the form and reconcile by the original request ID, never re-send.
      if (!status || status >= 500 || status === 408) done();
      else {
        setError(connectionError(err, t));
        if (status === 409 || status === 404 || (status === 403 && response?.data?.error?.code !== "incorrect_password")) {
          setChanged(true);
          reload();
        }
      }
    } finally { setBusy(false); }
  }
  return <Dialog title={w(place ? "preview" : "cancel")} busy={busy} close={close}>
    <form className="money-form credential-form venue-review" onSubmit={confirm}>
      <strong className="gold">{venues[venue]} · {w("ticket")}</strong>
      {intent.host && <p>{intent.host}</p>}
      <div className="form-row"><span>{asset(symbol)}/USDT</span><b>{t(...sideLabel[side])}</b></div>
      <div className="form-row"><span>{t("委托价格", "Limit price")}</span><b>{price} USDT</b></div>
      <div className="form-row"><span>{t("数量", "Size")}</span><b>{quantity} {asset(symbol)}</b></div>
      <div className="form-row"><span>{w("amount")}</span><b>{orderValue(price, quantity)} USDT</b></div>
      {!place && <><p>{w("client")} · {intent.order.client_id}</p><p>{w("cancelHint")}</p></>}
      <CurrentPassword email={email} />
      {error && <p role="alert" className="down">{error}</p>}
      {disabled && !error && <p role="alert" className="down">{w("sandbox_conflict")}</p>}
      <button className="primary" disabled={busy || disabled || changed}>{w(place ? "place" : "confirmCancel")}</button>
    </form>
  </Dialog>;
}
