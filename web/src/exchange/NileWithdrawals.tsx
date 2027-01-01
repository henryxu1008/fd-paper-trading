import { useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { errorCode, localError, useT, type Translate } from "./language";
import { nileText } from "./locales/nile";
import { Loading } from "./ui";

const customerPath = "/exchange/funding/nile/withdrawals";
const adminPath = "/exchange/admin/funding/nile/withdrawals";
const statuses = {
  pending: "awaitingReview", approved: "approved", rejected: "rejected", confirming: "confirming",
  failed: "payoutFailed", mismatch: "payoutMismatch", paid: "paid",
} as const;
type State = keyof typeof statuses;
type Withdrawal = { id: string; destination: string; state: State; amount: string; reason: string | null; tx_id: string | null };
type Disabled = { enabled: false };
type CustomerPage = Disabled | { enabled: true; eligible: boolean; available: string; frozen: string; paid: string; items: Withdrawal[] };
type AdminRow = Withdrawal & { email: string; payout_address: string | null; operator: boolean };
type AdminPage = Disabled | { enabled: true; contract: string; items: AdminRow[]; next: number | null };

function withdrawalError(err: unknown, t: Translate, w: ReturnType<typeof nileText>) {
  const code = errorCode(err);
  switch (code) {
    case "nile_invalid_destination": case "nile_invalid_amount": case "nile_insufficient":
    case "nile_withdrawal_conflict": case "nile_payout_mismatch": case "nile_address_required":
    case "tron_unavailable": return w(code);
    case "nile_disabled": return w("withdrawOff");
    case "nile_identity_required": return w("withdrawLocked");
    default: return localError(err, t);
  }
}

function TxLink({ hash }: { hash: string }) {
  return <a href={"https://nile.tronscan.org/#/transaction/" + hash} target="_blank" rel="noreferrer">
    <code className="nile-break">{hash}</code>
  </a>;
}

export function NileWithdrawals({ owner, portuguese }: { owner: string; portuguese: boolean }) {
  const t = useT(), w = nileText(t, portuguese), cache = useQueryClient();
  const queryKey = ["exchange", "funding", "nile-withdrawals", owner];
  const overview = useQuery({ queryKey, retry: false,
    queryFn: async ({ signal }) => (await api.get<CustomerPage>(customerPath, { signal })).data });
  const [destination, setDestination] = useState("");
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<{ id: string; address: string; amount: string } | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const address = destination.trim(), value = amount.trim().replace(",", ".");
    if (!/^(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,6})?$/.test(value) || Number(value) <= 0) {
      setError(w("nile_invalid_amount"));
      return;
    }
    if (request.current?.address !== address || request.current.amount !== value) {
      request.current = { id: crypto.randomUUID(), address, amount: value };
    }
    setBusy(true);
    setError("");
    try {
      await api.post(customerPath, { request_id: request.current.id, destination: address, amount: value }, { timeout: 12000 });
      setAmount("");
      request.current = null;
    } catch (err) {
      setError(withdrawalError(err, t, w));
    } finally {
      await cache.invalidateQueries({ queryKey });
      setBusy(false);
    }
  }

  const data = overview.data;
  if (!data) return <Loading retry={overview.isError ? overview.refetch : undefined} />;
  if (!data.enabled) return <div className="funding-notice" role="status"><p>{w("withdrawOff")}</p></div>;
  return <div className="nile-deposit" aria-busy={busy}>
    <h3>{w("withdrawTitle")}</h3>
    <div className="funding-notice"><p>{w("withdrawOnly")}</p></div>
    <dl className="nile-addresses">
      <div><dt>{w("available")}</dt><dd><strong>{data.available}</strong></dd></div>
      <div><dt>{w("frozen")}</dt><dd>{data.frozen}</dd></div>
      <div><dt>{w("paidTotal")}</dt><dd>{data.paid}</dd></div>
    </dl>
    {data.eligible ? <form className="nile-withdrawal-form" onSubmit={submit}>
      <label>{w("destination")}<input value={destination} onChange={event => setDestination(event.target.value)}
        minLength={34} maxLength={34} autoComplete="off" spellCheck={false} required disabled={busy} /></label>
      <label>{w("withdrawAmount")}<input value={amount} onChange={event => setAmount(event.target.value)}
        inputMode="decimal" maxLength={25} autoComplete="off" required disabled={busy} /></label>
      <button className="primary" disabled={busy || data.available === "0.000000"}>{w("withdrawSubmit")}</button>
    </form> : <p>{w("withdrawLocked")}</p>}
    {error && <p className="down" role="alert">{error}</p>}
    <section className="nile-history">
      <h3>{w("withdrawHistory")}</h3>
      {data.items.length ? data.items.map(row => <article className="nile-withdrawal-item" key={row.id}>
        <strong>{row.amount} · {w(statuses[row.state])}</strong>
        <code className="nile-break">{row.destination}</code>
        {row.reason && <span>{w("reason")} · {row.reason}</span>}
        {row.tx_id && <TxLink hash={row.tx_id} />}
      </article>) : <p>{w("withdrawEmpty")}</p>}
    </section>
  </div>;
}

function ReviewRow({ row, contract, refresh }: { row: AdminRow; contract: string; refresh: () => Promise<void> }) {
  const t = useT(), w = nileText(t);
  const [reason, setReason] = useState("");
  const [hash, setHash] = useState(row.tx_id ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function act(decision: "approved" | "rejected" | "payout") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const path = `${adminPath}/${row.id}`;
      if (decision === "payout") {
        await api.post(path + "/payout", { tx_id: row.state === "confirming" ? row.tx_id : hash.trim() }, { timeout: 12000 });
      } else await api.post(path + "/review", { decision, reason: decision === "rejected" ? reason.trim() : null });
    } catch (err) {
      setError(withdrawalError(err, t, w));
    } finally {
      await refresh();
      setBusy(false);
    }
  }

  const canPay = row.operator && ["approved", "confirming", "failed", "mismatch"].includes(row.state);
  return <article className="nile-withdrawal-item" aria-busy={busy}>
    <div className="page-top"><strong>{row.email}</strong><span>{row.amount} · {w(statuses[row.state])}</span></div>
    <div>{w("destination")} · <code className="nile-break">{row.destination}</code></div>
    {row.reason && <div>{w("reason")} · {row.reason}</div>}
    {row.tx_id && <TxLink hash={row.tx_id} />}
    {row.state === "pending" && <form className="nile-withdrawal-form" onSubmit={event => {
      event.preventDefault(); if (reason.trim()) void act("rejected");
    }}>
      <button type="button" className="primary" disabled={busy} onClick={() => void act("approved")}>{w("approve")}</button>
      <label>{w("reason")}<input maxLength={160} value={reason} onChange={event => setReason(event.target.value)} required /></label>
      <button className="outline" disabled={busy || !reason.trim()}>{w("reject")}</button>
    </form>}
    {canPay && <form className="nile-withdrawal-form" onSubmit={event => { event.preventDefault(); void act("payout"); }}>
      <div>{w("payoutSender")} · <code className="nile-break">{row.payout_address}</code></div>
      <div>{w("contract")} · <code className="nile-break">{contract}</code></div>
      {row.state === "approved" && <p>{w("payoutHelp")}</p>}
      {row.state !== "confirming" && <label>{w("tx")}<input value={hash} onChange={event => setHash(event.target.value)}
        maxLength={64} pattern="[0-9a-fA-F]{64}" required autoComplete="off" spellCheck={false} disabled={busy} /></label>}
      <button className="primary" disabled={busy}>{w("verifyPayout")}</button>
    </form>}
    {error && <p className="down" role="alert">{error}</p>}
  </article>;
}

export function NileWithdrawalQueue({ owner }: { owner: string }) {
  const t = useT(), w = nileText(t), cache = useQueryClient();
  const [status, setStatus] = useState<State | "">("");
  const [offset, setOffset] = useState(0);
  const queryKey = ["exchange", "admin", "nile-withdrawals", owner];
  const page = useQuery({ queryKey: [...queryKey, status, offset], retry: false,
    queryFn: async ({ signal }) => (await api.get<AdminPage>(adminPath, { signal, params: { offset, state: status || undefined } })).data });
  const data = page.data;
  if (!data) return <Loading retry={page.isError ? page.refetch : undefined} />;
  if (!data.enabled) return <p>{w("withdrawOff")}</p>;
  return <section className="panel activity nile-withdrawal-queue">
    <label>{w("status")}<select value={status} onChange={event => { setStatus(event.target.value as State | ""); setOffset(0); }}>
      <option value="">{w("allWithdrawals")}</option>
      {(Object.keys(statuses) as State[]).map(state => <option key={state} value={state}>{w(statuses[state])}</option>)}
    </select></label>
    {data.items.length ? data.items.map(row => <ReviewRow key={row.id} row={row} contract={data.contract}
      refresh={() => cache.invalidateQueries({ queryKey })} />) : <p>{w("withdrawEmpty")}</p>}
    <div className="ledger-nav">
      <button className="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>{t("上一页", "Previous")}</button>
      <button className="outline" disabled={data.next === null} onClick={() => data.next !== null && setOffset(data.next)}>{t("下一页", "Next")}</button>
    </div>
  </section>;
}
