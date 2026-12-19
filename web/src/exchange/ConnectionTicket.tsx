import { useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { sideLabel, useT } from "./language";
import { connectionText } from "./locales/connections";
import { connectionError, endpoint, orderValue, pairs, venues, type Order, type Ticket, type Venue } from "./connectionOrders";

export type Intent = { kind: "place"; order: Ticket } | { kind: "cancel"; order: Order };

export function ConnectionTicket({ venue, disabled, preview }: {
  venue: Venue; disabled: boolean; preview: (intent: Intent) => void;
}) {
  const t = useT(), w = connectionText(t);
  const [symbol, setSymbol] = useState<Ticket["symbol"]>("BTCUSDT");
  const [side, setSide] = useState<Ticket["side"]>("BUY");
  const [price, setPrice] = useState("");
  const [quantity, setQuantity] = useState("");
  const total = orderValue(price, quantity);
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!disabled && total) preview({ kind: "place", order: { venue, request_id: crypto.randomUUID(), symbol, side, price, quantity } });
  }
  return <form className="panel venue-ticket" onSubmit={submit} autoComplete="off">
    <h2>{w("ticket")} · GTC</h2>
    <fieldset disabled={disabled}>
      <label>{t("交易对", "Pair")}
        <select value={symbol} onChange={e => { setSymbol(e.target.value as Ticket["symbol"]); setPrice(""); setQuantity(""); }}>
          {Object.entries(pairs).map(([id, base]) => <option key={id} value={id}>{base}/USDT</option>)}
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
      <label>{t("数量", "Size")} ({pairs[symbol]})
        <input required inputMode="decimal" placeholder="0.00" value={quantity} onChange={e => setQuantity(e.target.value)} />
      </label>
    </fieldset>
    <div className="venue-value"><span>{w("amount")}</span><b>{total ?? "—"} USDT</b></div>
    {price && quantity && !total && <p role="alert" className="down">{w("invalid")}</p>}
    <button className="primary" disabled={disabled || !total}>{w("preview")}</button>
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
        place ? { request_id, symbol, side, price, quantity, current_password } : { current_password },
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
      <div className="form-row"><span>{pairs[symbol]}/USDT</span><b>{t(...sideLabel[side])}</b></div>
      <div className="form-row"><span>{t("委托价格", "Limit price")}</span><b>{price} USDT</b></div>
      <div className="form-row"><span>{t("数量", "Size")}</span><b>{quantity} {pairs[symbol]}</b></div>
      <div className="form-row"><span>{w("amount")}</span><b>{orderValue(price, quantity)} USDT</b></div>
      {!place && <><p>{w("client")} · {intent.order.client_id}</p><p>{w("cancelHint")}</p></>}
      <CurrentPassword email={email} />
      {error && <p role="alert" className="down">{error}</p>}
      {disabled && !error && <p role="alert" className="down">{w("sandbox_conflict")}</p>}
      <button className="primary" disabled={busy || disabled || changed}>{w(place ? "place" : "confirmCancel")}</button>
    </form>
  </Dialog>;
}
