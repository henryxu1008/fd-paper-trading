import { useState, type FormEvent } from "react";
import Decimal from "decimal.js";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { amount, fmt, utc } from "./format";
import { useT } from "./language";
import { automationText, automationLabel } from "./locales/automation";
import { liveText } from "./locales/venues";
import type { PortfolioRisk, RiskCaps } from "./venueModel";

const keys = ["max_gross", "max_pending", "max_orders", "max_daily", "max_auto", "max_drawdown_pct"] as const;
type Field = typeof keys[number];
const unit = (k: Field) => k === "max_orders" ? "" : k === "max_drawdown_pct" ? " %" : " USDT";

export function RiskNotice({ risk, view }: { risk: PortfolioRisk; view?: () => void }) {
  const t = useT(), w = automationText(t);
  const reasons = new Set(risk.reasons.map(key => key === "circuit" ? risk.circuit ?? key : key));
  return <div className="risk-notice">
    <div className="gold" role="status"><b>{risk.circuit ? w("trip") : w("restricted")}</b>
      <p>{Array.from(reasons).map(key => automationLabel(key, t)).join(" · ")}</p>
    </div>
    {view && <button className="outline" onClick={view}>{w("openRisk")}</button>}
  </div>;
}

type Props = { risk: PortfolioRisk; email: string; disabled: boolean; send: (data: object) => void };

function LimitsForm({ risk, email, disabled, send, reset, close }: Props & { reset: boolean; close: () => void }) {
  const t = useT(), w = automationText(t);
  const [review] = useState(risk.review_id);
  const [draft, setDraft] = useState(() => Object.fromEntries(keys.map(k => [k, String(risk.limits?.[k] ?? "")])));
  const stale = review !== risk.review_id;
  const valid = reset || (keys.every(key => /^(?:0|[1-9]\d{0,11})(?:\.\d{1,8})?$/.test(draft[key]) &&
      new Decimal(draft[key]).gt(0)) && /^[1-9]\d{0,4}$/.test(draft.max_orders) && Number(draft.max_orders) <= 10000 &&
    new Decimal(draft.max_drawdown_pct).lte(100) && new Decimal(draft.max_daily).lte(risk.capacity) &&
    new Decimal(draft.max_auto).lte(draft.max_daily));
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || disabled || stale) return;
    const input = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement;
    const current_password = input.value;
    input.value = "";
    close();
    send({ review_id: review, current_password, ...(reset ? { action: "reset" } :
      { action: "configure", limits: { ...draft, max_orders: Number(draft.max_orders) } }) });
  }
  return <Dialog title={w(reset ? "reset" : "riskForm")} close={close}>
    <form className="money-form credential-form risk-policy" onSubmit={submit}>
      <p>{w("capSum")} · {amount(risk.capacity)} USDT</p>
      {reset || risk.reasons.includes("membership") ? <p className="gold">{w("rebase")}</p> : null}
      {reset ? <strong>{w("equity")} · {amount(risk.equity)} USDT</strong> :
        <div className="risk-fields">{keys.map(key => <label key={key}>{w(key)}{unit(key)}
          <input value={draft[key]} required inputMode={key === "max_orders" ? "numeric" : "decimal"}
            autoComplete="off" maxLength={21} onChange={e => setDraft({ ...draft, [key]: e.target.value.trim() })} />
        </label>)}</div>}
      {!valid && <p>{w("positive")}</p>}
      <p className="gold">{w("riskSave")}</p>
      <CurrentPassword email={email} />
      {stale && <p role="alert" className="down">{liveText(t)("changed")}</p>}
      <button className="primary" disabled={!valid || disabled || stale}>{liveText(t)("verify")}</button>
    </form>
  </Dialog>;
}

function effectiveLimits({ effective_limits, limits, capacity }: PortfolioRisk) {
  if (effective_limits) return effective_limits;
  // Older portfolio responses predate the server's effective limits.
  const daily = Decimal.min(capacity, limits?.max_daily ?? capacity);
  return { max_daily: daily.toString(), max_auto: Decimal.min(daily, limits?.max_auto ?? capacity).toString(),
    max_pending: limits?.max_pending ?? capacity };
}

function Usage({ label, value, limit, configured, suffix = "" }: {
  label: string; value: string | number | null; limit?: string | number; configured?: string; suffix?: string;
}) {
  const w = automationText(useT());
  const ratio = value != null && limit && new Decimal(limit).gt(0) ? new Decimal(value).div(limit).times(100) : null;
  return <div className="risk-usage">
    <dt>{label}</dt>
    <dd className={ratio?.gte(100) ? "down" : ""}>
      {value == null ? "—" : suffix === "%" ? fmt(value, 2) : amount(value)}{limit != null && " / " + amount(limit)}{suffix}
    </dd>
    {ratio && <progress aria-label={label} value={Math.min(100, ratio.toNumber())} max={100} />}
    {configured && limit != null && !new Decimal(configured).eq(limit) &&
      <small className="gold">{w("configuredCap")} · {amount(configured)} USDT</small>}
  </div>;
}

export function VenueRisk(props: Props) {
  const { risk, disabled } = props;
  const t = useT(), w = automationText(t);
  const [editing, setEditing] = useState(false);
  const limits: RiskCaps | null = risk.limits;
  const effective = effectiveLimits(risk);
  const equityReady = risk.equity_ready !== false;
  const reset = !!risk.circuit && !risk.reasons.includes("membership");
  const available = new Decimal(risk.manual_room).gt(0);
  const canReview = equityReady && risk.accounts > 0 && new Decimal(risk.equity).gt(0) &&
    !risk.reasons.some(r => ["uncertain", "stale", "unpriced", "margin", "recovery"].includes(r));
  return <section className="panel portfolio-risk">
    <div className="live-line">
      <h2>{w("portfolio")} · USDT {!risk.reasons.length && <span className={available ? "up" : "gold"}>
        {w(available ? "clear" : "exhausted")}</span>}</h2>
      {risk.accounts > 0 && <button className="outline" disabled={disabled || !canReview}
        onClick={() => setEditing(true)}>{w(reset ? "reset" : "riskForm")}</button>}
    </div>
    <p>{w("scope")}</p>
    {!!risk.reasons.length && <RiskNotice risk={risk} />}
    {!limits && risk.accounts > 0 && <p className="gold">{w("noPolicy")}</p>}
    <dl className="risk-summary">
      <Usage label={w("gross")} value={risk.gross} limit={limits?.max_gross} />
      <Usage label={w("pending")} value={risk.pending} limit={effective.max_pending} configured={limits?.max_pending} />
      <Usage label={w("order_count")} value={risk.orders} limit={limits?.max_orders} />
      <Usage label={w("daily")} value={risk.daily} limit={effective.max_daily} configured={limits?.max_daily} />
      <Usage label={w("auto")} value={risk.auto} limit={effective.max_auto} configured={limits?.max_auto} />
      {limits ? <Usage label={w("drawdown")} value={equityReady ? risk.drawdown_pct : null} limit={limits.max_drawdown_pct} suffix="%" />
        : <Usage label={w("room")} value={risk.manual_room} />}
    </dl>
    {limits && <p><strong>{w("room")} · {amount(risk.manual_room)} USDT</strong> · {w("roomHint")}</p>}
    <dl className="live-checks">
      <div><dt>{w("equity")}</dt><dd>{equityReady ? amount(risk.equity) : "—"}</dd></div>
      <div><dt>{w("equityPeak")}</dt><dd>{limits ? amount(risk.peak) : "—"}</dd></div>
      <div><dt>{w("spot")}</dt><dd>{amount(risk.spot)}</dd></div>
      <div><dt>{w("swaps")}</dt><dd>{amount(risk.swaps)}</dd></div>
      <div><dt>{w("allocated")}</dt><dd>{amount(risk.allocated)}</dd></div>
      <div><dt>{w("capSum")}</dt><dd>{amount(risk.capacity)}</dd></div>
    </dl>
    {Object.keys(risk.symbols).length > 0 && <>
      <h3>{w("byAsset")}</h3>
      <dl className="live-checks">{Object.entries(risk.symbols).map(([asset, value]) =>
        <div key={asset}><dt>{asset}</dt><dd>{amount(value)}</dd></div>)}</dl>
    </>}
    <p>{w("drawInfo")} {risk.since && utc(risk.since, true) + " UTC"}</p>
    {editing && <LimitsForm {...props} disabled={disabled || !canReview} reset={reset} close={() => setEditing(false)} />}
  </section>;
}
