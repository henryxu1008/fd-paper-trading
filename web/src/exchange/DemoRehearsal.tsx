import { useEffect, useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { IconChecklist } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { asset, connectionError, demoSites, endpoint, orderValue, type DemoReceipt, type DemoSite } from "./connectionOrders";
import { utc } from "./format";
import { useT } from "./language";
import { connectionText } from "./locales/connections";
import { rehearsalText } from "./locales/rehearsal";

const base = endpoint + "/okx/rehearsals/";
const phrase = "OKX DEMO";
type Preview = {
  stage: "ready" | "missing" | "disabled" | "pending" | "clock" | "stale" | "spec" | "limit" |
    "permissions" | "mode" | "funds" | "restricted" | "auth" | "unavailable" | "site";
  review_id: string | null;
  market: null | {
    symbol?: string; site?: DemoSite;
    price: string; quantity: string; value: string; tick: string; step: string; minimum: string;
    bid: string; ask: string; skew_ms: number; expires_at: number;
  };
};
type Review = { id: string; action: "run" | "resume"; quantity: string; price: string };
type Props = {
  email: string; enabled: boolean; configured: boolean; disabled: boolean;
  symbols?: string[]; site?: DemoSite | null; receipt?: DemoReceipt | null; reload: () => Promise<unknown>;
};

function Receipt({ receipt }: { receipt: DemoReceipt }) {
  const t = useT(), w = rehearsalText(t), c = connectionText(t);
  const steps = [
    ["started", receipt.started_at], ["observed", receipt.observed_at],
    ["accepted", receipt.cancel_at], ["final", receipt.finished_at],
  ] as const;
  return <div className="demo-receipt">
    <strong>{w("latest")} · <span className={receipt.result === "passed" ? "up" : "gold"}>{w(receipt.result)}</span></strong>
    <ol>{steps.map(([key, at], i) => <li key={key} className={at ? "complete" : ""}>
      <b>{i + 1}</b><div>{w(key)}<small>{at ? utc(at) + " UTC" : "—"}</small></div>
    </li>)}</ol>
    <p>{w("siteLabel")} · {demoSites[receipt.site ?? "global"]}</p>
    <p>{c("request")} · {receipt.request_id} · {utc(receipt.started_at, true)} UTC</p>
    <p>{c(receipt.status)} · {t("成交 / 委托量", "Filled / Ordered")} · {receipt.filled ?? "—"} / {receipt.quantity} {asset(receipt.symbol ?? "BTCUSDT")}
      {receipt.result === "passed" && receipt.expires_at && <> · {w("validUntil")} {utc(receipt.expires_at, true)} UTC</>}</p>
  </div>;
}

export function DemoRehearsal({ email, enabled, configured, disabled, receipt, reload, site = "global", symbols = ["BTCUSDT"] }: Props) {
  const t = useT(), w = rehearsalText(t), c = connectionText(t);
  const [symbol, setSymbol] = useState(symbols[0]);
  const [preview, setPreview] = useState<Preview>();
  const [review, setReview] = useState<Review>();
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [, tick] = useState(0);
  const market = preview?.market;
  const pending = receipt?.result === "pending";
  const unit = asset(pending ? receipt.symbol ?? "BTCUSDT" : symbol);
  const siteMismatch = !site || (pending ? (receipt.site ?? "global") !== site
    : !!market && ((market.site ?? "global") !== site || (market.symbol ?? "BTCUSDT") !== symbol));
  const expires = market?.expires_at;
  useEffect(() => {
    if (!expires || expires * 1000 <= Date.now()) return;
    const timer = window.setTimeout(() => tick(n => n + 1), expires * 1000 - Date.now() + 1);
    return () => window.clearTimeout(timer);
  }, [expires]);
  const stage = preview?.stage === "ready" && expires && Date.now() >= expires * 1000 ? "stale" : preview?.stage;
  const ready = stage === "ready" && preview?.review_id && market && enabled && configured && !pending && !siteMismatch;
  const run = review?.action === "run";
  const blocked = busy || disabled || siteMismatch || (run ? !ready || confirmation !== phrase :
    !pending || !configured || receipt?.request_id !== review?.id);

  async function check() {
    const token = useAuth.getState().token;
    setPreview(undefined);
    setError("");
    setBusy(true);
    try {
      const { data } = await api.post<Preview>(base + "preview", symbols.length === 1 && symbol === "BTCUSDT" ? {} : { symbol }, { timeout: 30000 });
      if (token !== useAuth.getState().token) return;
      setPreview(data);
      if (data.stage === "pending") await reload();
    } catch (err) { setError(connectionError(err, t)); }
    finally { setBusy(false); }
  }

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!review || blocked || (run && (!expires || Date.now() >= expires * 1000))) return;
    const form = event.currentTarget;
    const current_password = new FormData(form).get("current_password");
    const token = useAuth.getState().token;
    form.reset();
    setBusy(true);
    setError("");
    try {
      await api.post(base + review.id + "/" + review.action,
        run ? { current_password, confirmation } : { current_password }, { timeout: 45000 });
    } catch (err) {
      const status = isAxiosError(err) ? err.response?.status : undefined;
      setError(!status || status >= 500 || status === 408 ? c("uncertain") : connectionError(err, t));
    } finally {
      // Even on timeout the venue may have received the order. Only re-read the original record.
      setPreview(undefined);
      setConfirmation("");
      setReview(undefined);
      if (token === useAuth.getState().token) await reload();
      setBusy(false);
    }
  }

  return <section className="panel demo-rehearsal">
    <div className="demo-heading">
      <div><h2><IconChecklist size={20} />{w("title")}</h2>
        {site && <p>{w("siteLabel")} · {demoSites[site]}</p>}<p>{w("intro")}</p></div>
      {!pending && symbols.length > 1 && <label>{c("demoPair")}
        <select value={symbol} disabled={disabled || busy || !!review} onChange={e => {
          setSymbol(e.target.value); setPreview(undefined); setError("");
        }}>{symbols.map(s => <option key={s} value={s}>{asset(s)}/USDT</option>)}</select>
      </label>}
      {!pending && <button className="outline" disabled={disabled || busy} onClick={check}>{w("preview")}</button>}
    </div>
    {busy && !review && <p role="status">{w("progress")}</p>}
    {error && <p className="down" role="alert">{error}</p>}
    {siteMismatch && <p className="gold" role="alert">{w(pending ? "siteRecovery" : "site")}</p>}
    {preview && stage && !pending && !siteMismatch && <div className="demo-result">
      {market && <>
        <strong>{w("market")} · {unit}/USDT</strong>
        <dl>{([["skew", market.skew_ms + " ms"], ["bid", market.bid + " USDT"], ["tick", market.tick],
          ["step", market.step], ["min", market.minimum]] as const).map(([key, value]) =>
          <div key={key}><dt>{w(key)}</dt><dd>{value}</dd></div>)}</dl>
      </>}
      <p role="status" className={ready ? "up" : "gold"}>
        {stage === "auth" || stage === "restricted" || stage === "unavailable" ? c(`sandbox_${stage}`) : w(stage)}
      </p>
      {ready && market && preview.review_id && <div className="demo-heading">
        <div><strong>{market.quantity} {unit} × {market.price} USDT · {market.value} USDT</strong>
          <p>{w("expires")} {utc(market.expires_at, true)} UTC</p></div>
        <button className="primary" disabled={disabled || busy} onClick={() => setReview({
          id: preview.review_id!, action: "run", price: market.price, quantity: market.quantity,
        })}>{w("review")}</button>
      </div>}
    </div>}
    {receipt && <Receipt receipt={receipt} />}
    <div className="demo-heading">
      <Link className="text-action" to="/venues?tab=checks">{w("release")}</Link>
      {pending && <button className="outline" disabled={disabled || busy || !configured || siteMismatch} onClick={() => setReview({
        id: receipt.request_id, action: "resume", price: receipt.price, quantity: receipt.quantity,
      })}>{w("resume")}</button>}
    </div>
    {review && <Dialog title={w(run ? "review" : "resume")} busy={busy}
      close={() => { setReview(undefined); setConfirmation(""); }}>
      <form className="money-form credential-form venue-review" onSubmit={confirm}>
        <strong className="gold">OKX Demo · {unit}/USDT · Post Only</strong>
        {site && <p>{w("siteLabel")} · {demoSites[site]}</p>}
        <p>{w(run ? "terms" : "resumeHint")}</p>
        {!run && <p>{c("request")} · {review.id}</p>}
        <div className="form-row"><span>{t("委托价格", "Limit price")}</span><b>{review.price} USDT</b></div>
        <div className="form-row"><span>{t("数量", "Size")}</span><b>{review.quantity} {unit}</b></div>
        <div className="form-row"><span>{c("amount")}</span><b>{orderValue(review.price, review.quantity)} USDT</b></div>
        {run && <label>{w("phrase")} · {phrase}
          <input autoComplete="off" required value={confirmation} onChange={e => setConfirmation(e.target.value)} />
        </label>}
        <CurrentPassword email={email} />
        {busy && <p role="status">{w("progress")}</p>}
        {run && stage === "stale" && !busy && <p role="alert" className="gold">{w("stale")}</p>}
        <button className="primary" disabled={blocked}>{w(run ? "confirm" : "resume")}</button>
      </form>
    </Dialog>}
  </section>;
}
