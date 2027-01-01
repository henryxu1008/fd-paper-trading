import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { IconArrowDownRight, IconArrowUpRight } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import type { Block } from "./disciplineState";
import { disciplineText } from "./locales/discipline";
import { expiries, optionText, type Expiry } from "./locales/timedOptions";
import { amount } from "./format";
import { errorCode, localError, useT } from "./language";
import { currentQuote } from "./marketSnapshot";
import type { Market, Portfolio, Snapshot, TimedOptionOrder } from "./types";
import { Loading } from "./ui";
import "./timed-options.css";

type Terms = { revision: number; rates: Record<Expiry, number | null> };
const termsPath = "/exchange/options/terms";
const termsKey = ["exchange", "timed-option-terms"];
const stakePattern = /^[1-9][0-9]{0,8}(?:\.[0-9]{1,2})?$/;
const maxStake = "999999999.99";
const stakeShares = [25, 50, 75, 100];
const percentPattern = /^(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,2})?$/;
const percent = (bps: number) => new Decimal(bps).div(100).toString();

function useTerms(editing = false) {
  return useQuery({ queryKey: termsKey, retry: false, refetchOnWindowFocus: !editing,
    queryFn: async ({ signal }) => (await api.get<Terms>(termsPath, { signal })).data });
}

export function TimedOptions({ market, snapshot, wallet, blocked, verifying, retryRules }: {
  market: Market; snapshot: Snapshot; wallet?: Portfolio; blocked?: Block; verifying?: boolean; retryRules?: () => void;
}) {
  const t = useT(), w = optionText(t), terms = useTerms();
  const { signedIn, busy, stale, unavailable, checking, run } = useExchange();
  const [expiry, setExpiry] = useState<Expiry>(120);
  const [stake, setStake] = useState("");
  const [error, setError] = useState("");
  const [review, setReview] = useState<TimedOptionOrder>();
  const submitting = useRef(false);
  const rate = terms.data?.rates[expiry];
  const validStake = stakePattern.test(stake);
  const available = wallet?.risk?.spendable ?? wallet?.available ?? "0";
  const spendable = new Decimal(available);
  const editable = signedIn && !busy && rate != null;
  const noQuote = stale || unavailable || !currentQuote(market) || !market.open;
  const gated = busy || checking || noQuote || !!blocked || !!verifying || !!retryRules || wallet?.risk?.stale;

  useEffect(() => {
    if (!review) return;
    const cancel = () => { setReview(undefined); setError(w("refresh")); };
    const timer = window.setTimeout(cancel, 12000);
    document.addEventListener("visibilitychange", cancel);
    return () => { window.clearTimeout(timer); document.removeEventListener("visibilitychange", cancel); };
  }, [review, t]);

  function prepare(side: TimedOptionOrder["side"]) {
    setError("");
    if (!wallet || gated || rate == null) return;
    if (!validStake) return setError(w("invalidStake"));
    if (new Decimal(stake).gt(available)) return setError(t("可用余额不足。", "Insufficient account balance."));
    setReview({ symbol: market.symbol, quoted_at: snapshot.time, product: "options", side, duration: expiry,
      stake_usdt: stake, return_bps: rate });
  }

  async function submit() {
    if (!review || gated || submitting.current) return;
    if (review.return_bps !== terms.data?.rates[expiry] || snapshot.time < review.quoted_at || snapshot.time - review.quoted_at > 12) {
      setReview(undefined);
      setError(w("refresh"));
      return;
    }
    submitting.current = true;
    setReview(undefined);
    try {
      if (await run({ action: "place", order: review }) === "rejected") await terms.refetch();
      else setStake("");
    } finally {
      submitting.current = false;
    }
  }

  if (!terms.data) return <Loading retry={terms.isError ? terms.refetch : undefined} />;
  const expected = rate == null || !validStake ? "—" : new Decimal(stake).mul(rate).div(10_000).toFixed(8);
  const directionDisabled = !wallet || gated || rate == null;
  return <div className="timed-option-ticket">
    <header className="timed-option-heading">
      <h3>{w("title")}</h3>
      <span>{market.symbol}</span>
    </header>
    <label>{w("expiry")}<select value={expiry} disabled={busy} onChange={event => {
      setExpiry(Number(event.target.value) as Expiry); setError("");
    }}>
      {expiries.map(seconds => <option key={seconds} value={seconds}>{w(`seconds${seconds}`)}</option>)}
    </select></label>
    <label>{w("stake")}<input inputMode="decimal" autoComplete="off" value={stake} placeholder="1.00"
      disabled={!editable} maxLength={12}
      onChange={event => { setStake(event.target.value); setError(""); }} /></label>
    <div className="timed-option-allocation" role="group" aria-label={w("allocation")}>
      {stakeShares.map(share => {
        const allocation = spendable.mul(share).div(100);
        const next = allocation.toDecimalPlaces(2, Decimal.ROUND_DOWN);
        return <button key={share} type="button" className="outline"
          disabled={!editable || next.lt(1) || next.gt(maxStake)}
          onClick={() => { setStake(next.toFixed(2)); setError(""); }}>{share}%</button>;
      })}
    </div>
    <dl className="timed-option-summary">
      <div><dt>{t("可用余额", "Available")}</dt><dd>{signedIn ? `${amount(available)} USDT` : "—"}</dd></div>
      <div><dt>{w("reference")}</dt><dd>{noQuote ? "—" : `${amount(market.mark_price ?? market.price)} ${market.quote}`}</dd></div>
      <div><dt>{w("profit")}</dt><dd>{rate == null ? w("unavailable") : `${percent(rate)}%`}</dd></div>
      <div className="timed-option-profit"><dt>{w("estimated")}</dt>
        <dd className={expected === "—" ? undefined : "up"}>{expected === "—" ? expected : `+${amount(expected)} USDT`}</dd></div>
    </dl>
    {blocked && <p role="status" className="down">{disciplineText(t)(blocked)}</p>}
    {retryRules && <button type="button" className="outline" onClick={retryRules}>{t("重新检查", "Check again")}</button>}
    {error && <p role="alert" className="down">{error}</p>}
    {signedIn ? <div className="timed-option-actions">
      <button type="button" className="place long" disabled={directionDisabled} onClick={() => prepare("CALL")}>
        <IconArrowUpRight size={19} aria-hidden="true" />{t("看涨", "Call")}
      </button>
      <button type="button" className="place short" disabled={directionDisabled} onClick={() => prepare("PUT")}>
        <IconArrowDownRight size={19} aria-hidden="true" />{t("看跌", "Put")}
      </button>
    </div> : <Link className="primary" to="/login" state={{ from: `/options/${market.symbol}` }}>{t("登录", "Log in")}</Link>}
    <p className="ticket-hint">{w("mode")} {w("terms")}</p>
    {review && <Dialog title={w("review")} close={() => setReview(undefined)}>
      <p>{market.symbol} · {review.side === "CALL" ? t("看涨", "Call") : t("看跌", "Put")} · {w(`seconds${expiry}`)}</p>
      <dl className="timed-option-summary">
        <div><dt>{w("stake")}</dt><dd>{review.stake_usdt} USDT</dd></div>
        <div><dt>{w("profit")}</dt><dd>{percent(review.return_bps)}%</dd></div>
      </dl>
      <p>{w("quote")}</p>
      <button className="primary" disabled={gated} onClick={() => void submit()}>{w("confirm")}</button>
    </Dialog>}
  </div>;
}

export function TimedOptionSettings() {
  const terms = useTerms(true);
  const t = useT(), w = optionText(t);
  const [saved, setSaved] = useState(false);
  if (!terms.data) return <Loading retry={terms.isError ? terms.refetch : undefined} />;
  return <>
    <RateForm key={terms.data.revision} terms={terms.data} refresh={terms.refetch} saved={setSaved} />
    {saved && <p role="status">{w("saved")}</p>}
  </>;
}

function RateForm({ terms, refresh, saved }: { terms: Terms; refresh: () => unknown; saved: (status: boolean) => void }) {
  const t = useT(), w = optionText(t), cache = useQueryClient();
  const [rates, setRates] = useState(() => Object.fromEntries(expiries.map(seconds => [seconds,
    terms.rates[seconds] == null ? "" : percent(terms.rates[seconds]!)])));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(""); saved(false);
    const entries = expiries.map(seconds => [seconds, rates[seconds].trim().replace(",", ".")] as const);
    if (entries.some(([, value]) => value && (!percentPattern.test(value) || Number(value) < 0.01 || Number(value) > 100))) {
      setError(w("invalidRate"));
      return;
    }
    setBusy(true);
    try {
      const rates = Object.fromEntries(entries.map(([seconds, value]) => [seconds, value ? new Decimal(value).times(100).toNumber() : null]));
      const { data } = await api.put<Terms>("/exchange/admin/options/terms", { revision: terms.revision, rates });
      cache.setQueryData(termsKey, data);
      saved(true);
    } catch (err) {
      setError(errorCode(err) === "option_terms_changed" ? w("changed") : localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <form className="timed-rate-form" onSubmit={save}>
    <p>{w("help")}</p>
    {expiries.map(seconds => <label key={seconds}>{w(`seconds${seconds}`)}<span>
      <input inputMode="decimal" autoComplete="off" value={rates[seconds]} maxLength={6} disabled={busy}
        onChange={event => { setRates({ ...rates, [seconds]: event.target.value }); saved(false); }} />%
    </span></label>)}
    {error && <p role="alert" className="down">{error}</p>}
    <div className="timed-option-actions">
      <button className="primary" disabled={busy}>{w("save")}</button>
      <button type="button" className="outline" disabled={busy} onClick={() => void refresh()}>{t("刷新", "Refresh")}</button>
    </div>
  </form>;
}
