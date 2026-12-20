import { useState, type FormEvent } from "react";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { sideLabel, useT } from "./language";
import { liveText } from "./locales/venues";
import { automationText } from "./locales/automation";
import { connectionText } from "./locales/connections";
import { accountName, challenge, type Account, type Action } from "./venueModel";
import { asset } from "./connectionOrders";
import { NativeSummary } from "./VenueNative";

function Terms({ action }: { action: Action }) {
  const t = useT(), w = liveText(t);
  switch (action.kind) {
    case "recovery": return <>
      <p>{w("holdSteps")}</p>
      {!!action.review.missing_orders && <p className="down">{w("absentOrders")} · {action.review.missing_orders}</p>}
    </>;
    case "check_keys": return <p>{w("keysHint")}</p>;
    case "disarm": return <p>{w("disarmHint")}</p>;
    case "arm": return <><p>{w("armHint")}</p><p>{w("restarts")}</p></>;
    case "halt": return <p>{w("haltHint")}</p>;
    case "amend": return <>
      <strong>{action.order.symbol} · {t(...sideLabel[action.order.side])} #{action.order.venue_order_id}</strong>
      <div className="form-row"><span>{w("newTotal")}</span><b>{action.order.quantity} → {action.quantity}</b></div>
      <div className="form-row"><span>{w("newPrice")}</span><b>{action.order.price} → {action.price}</b></div>
      <div className="form-row"><span>{w("filledQty")}</span><b>{action.order.filled ?? "—"}</b></div>
      <p>{w("amendHelp")}</p>
    </>;
    case "submit":
    case "cancel": {
      const order = action.order;
      const swap = order.product === "swap";
      return <>
        <strong>{order.symbol} · {w(order.product)} · GTC · {t(...sideLabel[order.side])}</strong>
        {swap && <p>{w(order.margin_mode)} {order.leverage}× · {w("net")} {order.reduce_only && " · " + w("reduce")}</p>}
        <NativeSummary order={order} />
        {order.native && <p>{w("nativeHelp")}</p>}
        <div className="form-row"><span>{w(action.kind === "submit" && order.native?.kind === "oco" ? "tpLimit" : "price")}</span>
          <b>{order.price}</b></div>
        <div className="form-row"><span>{w("quantity")}</span><b>{order.quantity} {swap ? w("contracts") : asset(order.symbol)}</b></div>
        {action.kind === "submit" ? <>
          {swap && <p>{w("unit")} · {action.contractSize} {asset(order.symbol)}</p>}
          <div className="form-row"><span>{w(order.native?.kind === "oco" ? "maxExposure" : "amount")}</span><b>{action.value} USDT</b></div>
        </> : <><code>{action.order.client_id}</code>
          {action.order.peer && <p className="gold">{w("cancelGroup")}</p>}
          <p>{connectionText(t)("cancelHint")}</p></>}
      </>;
    }
    case "authorize": return <>
      <strong>{w(action.source.kind)} · {action.source.name} · {action.source.symbol}</strong>
      {action.source.version && <p>{automationText(t)("currentRelease")} · v{action.source.version}</p>}
      <code>{action.source.id}</code><b>{w("budget")} · {action.budget}</b><p>{w("planHelp")}</p>
    </>;
    case "pause": case "resume": case "exit": return <>
      <strong>{w(action.plan.kind)} · {action.plan.symbol}</strong><code>{action.plan.id}</code>
      {action.kind === "resume" && action.plan.version && <p>{automationText(t)("currentRelease")} · v{action.plan.version}</p>}
      <p>{w("spent")} · {action.plan.used} / {action.plan.budget} USDT</p>
      <p>{w(action.kind === "exit" ? "exitHelp" : action.kind === "pause" ? "pauseHelp" : "planHelp")}</p>
    </>;
  }
}

export function VenueConfirm({ account, email, action, disabled, busy, close, submit }: {
  account: Account; email: string; action: Action; disabled: boolean; busy: boolean; close: () => void;
  submit: (credentials: { current_password: string; confirmation?: string; review_id?: string }) => void;
}) {
  const t = useT(), w = liveText(t);
  const [phrase, setPhrase] = useState("");
  const exact = "LIVE " + account.id;
  const typed = challenge(action);
  const [reviewed, setReviewed] = useState(false);
  const restoring = action.kind === "recovery";
  const readOnly = restoring || action.kind === "check_keys";
  const ready = !busy && !disabled && (!restoring || reviewed) && (!typed || phrase === exact);
  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready) return;
    const field = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement;
    const current_password = field.value;
    field.value = "";
    if (readOnly || action.kind === "disarm") submit({ current_password, review_id: account.review_id });
    else submit(typed ? { current_password, confirmation: phrase, review_id: account.review_id } : { current_password });
  }
  return <Dialog title={w(action.kind)} close={close} busy={busy}>
    <form className="money-form credential-form live-confirm" onSubmit={confirm}>
      <strong className={readOnly ? "gold" : "down"}>
        {w(readOnly ? "readonly" : "risk")} · {accountName(account)}
      </strong>
      <Terms action={action} />
      {typed && <>
        <p className="down">{w("alert")}</p>
        <label>{w("type")} <code>{exact}</code>
          <input required autoComplete="off" spellCheck={false} autoCapitalize="none"
            value={phrase} onChange={e => setPhrase(e.target.value)} />
        </label>
      </>}
      {restoring && <label className="restore-consent">
        <input type="checkbox" required checked={reviewed} onChange={event => setReviewed(event.target.checked)} />
        {w("holdConfirm")}
      </label>}
      <CurrentPassword email={email} />
      {disabled && !busy && <p role="alert" className="gold">{w("changed")}</p>}
      <button className={readOnly ? "primary" : "live-danger"} disabled={!ready}>
        {w("verify")} · {w(action.kind)}
      </button>
    </form>
  </Dialog>;
}
