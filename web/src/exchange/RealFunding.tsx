import { useRef, useState, type FormEvent, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { localError, useT } from "./language";
import { realFundingText } from "./locales/realFunding";
import { pages } from "./routes";
import { Loading } from "./ui";
import { Protected } from "./Wallet";
import { DepositSupportLink } from "./NileDeposits";

type Row = {
  id: string; kind: "deposit" | "withdrawal"; state: "pending" | "credited" | "approved" | "rejected" | "paid";
  amount: string; ticket: number | null; address: string | null; destination: string | null;
  reason: string | null; tx_id: string | null; log_index: number | null; email?: string;
};
type Disabled = { enabled: false; trading: false };
type Overview = Disabled | { enabled: true; trading: false; available: string; held: string; items: Row[] };
type Queue = Disabled | { enabled: true; trading: false; items: Row[]; next: number | null };
type Translator = ReturnType<typeof realFundingText>;

const customerPath = "/exchange/funding/real";
const adminPath = "/exchange/admin/funding/real";
const amountPattern = "(0|[1-9][0-9]{0,17})([.,][0-9]{1,6})?";
const transactionPattern = "[0-9a-fA-F]{64}";

const readAmount = (fields: FormData) => String(fields.get("amount")).trim().replace(",", ".");

function AmountInput({ w }: { w: Translator }) {
  return <label>{w("amount")}<input name="amount" required maxLength={25} pattern={amountPattern} inputMode="decimal" /></label>;
}

function Records({ items, w, actions }: { items: Row[]; w: Translator; actions?: (row: Row) => ReactNode }) {
  if (items.length === 0) return <p>{w("empty")}</p>;
  return <ul>{items.map(row => <li key={row.id}>
    <div><strong>{w(row.kind)}</strong> · {row.amount} USDT · {w(row.state)}</div>
    {row.email && <span>{row.email}</span>}
    {row.ticket !== null && <Link to={pages.support + (row.email ? "?staff=1&ticket=" : "?chat=deposit&ticket=") + row.ticket}>#{row.ticket}</Link>}
    {(row.address || row.destination) && <div>{w(row.address ? "address" : "destination")} <code className="nile-break">{row.address ?? row.destination}</code></div>}
    {row.reason && <small>{row.reason}</small>}
    {row.tx_id && <div>{w("tx")} <code className="nile-break">{row.tx_id}</code> · {w("log")} {row.log_index}</div>}
    {actions?.(row)}
  </li>)}</ul>;
}

export function RealFundingCustomer({ owner, portuguese, service, fallback }: {
  owner: string; portuguese: boolean; service: "deposit" | "withdraw"; fallback: ReactNode;
}) {
  const t = useT(), w = realFundingText(t, portuguese);
  const query = useQuery({ queryKey: ["exchange", "real-funding", owner],
    queryFn: async ({ signal }) => (await api.get<Overview>(customerPath, { signal })).data, retry: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const attempt = useRef<string>();
  const data = query.data;

  async function withdraw(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !data?.enabled) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    attempt.current ??= crypto.randomUUID();
    setBusy(true);
    setError("");
    try {
      await api.post(customerPath + "/withdrawals", { request_id: attempt.current,
        amount: readAmount(fields), destination: String(fields.get("destination")).trim() });
      attempt.current = undefined;
      form.reset();
      await query.refetch();
    } catch (err) {
      setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  if (!data) return <Loading retry={query.isError ? query.refetch : undefined} />;
  if (!data.enabled) return fallback;
  return <section className="nile-history">
    <h3>{w("title")}</h3>
    <p>{w("network")} · {w("noTrading")}</p>
    <dl className="nile-addresses">
      <div><dt>{w("available")}</dt><dd>{data.available} USDT</dd></div>
      <div><dt>{w("held")}</dt><dd>{data.held} USDT</dd></div>
    </dl>
    {service === "deposit" ? <div><DepositSupportLink portuguese={portuguese} /></div> : <form className="nile-withdrawal-form" onSubmit={withdraw}>
      <fieldset className="nile-withdrawal-form" disabled={busy}>
        <AmountInput w={w} />
        <label>{w("destination")}<input name="destination" required minLength={34} maxLength={34} autoComplete="off" /></label>
      </fieldset>
      <button className="primary" disabled={busy}>{w("withdrawal")}</button>
    </form>}
    {error && <p className="down" role="alert">{error}</p>}
    <h3>{w("history")}</h3>
    <Records items={data.items.filter(row => row.kind === (service === "deposit" ? "deposit" : "withdrawal"))} w={w} />
  </section>;
}

type Action = { kind: "begin" } | { kind: "approve" | "reject" | "verify"; row: Row };

function ReviewForm({ action, ticket, close, saved, w }: {
  action: Action; ticket: string; close: () => void; saved: () => void; w: Translator;
}) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const attempt = useRef<string>();
  const label = action.kind === "verify" && action.row.kind === "withdrawal" ? "verifyPayout" : action.kind;

  async function perform(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const password = String(fields.get("password"));
    setError("");
    setBusy(true);
    try {
      if (action.kind === "begin") {
        attempt.current ??= crypto.randomUUID();
        await api.post(adminPath + "/deposits", { current_password: password, request_id: attempt.current,
          ticket: Number(fields.get("ticket")), amount: readAmount(fields) });
      } else if (action.kind === "verify") {
        await api.post(adminPath + "/" + action.row.kind + "/" + action.row.id + "/reconcile", {
          current_password: password, tx_id: String(fields.get("tx")).trim().toLowerCase(), log_index: Number(fields.get("log")),
        });
      } else {
        await api.post(adminPath + "/withdrawals/" + action.row.id + "/review", {
          current_password: password, decision: action.kind === "approve" ? "approved" : "rejected",
          reason: String(fields.get("reason")).trim(),
        });
      }
      saved();
    } catch (err) {
      setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <form className="panel nile-withdrawal-item" onSubmit={perform}>
    <h2>{w(label)}</h2>
    {action.kind !== "begin" && <p>{action.row.email} · {action.row.amount} USDT</p>}
    <fieldset className="nile-withdrawal-form" disabled={busy}>
      {action.kind === "begin" ? <>
        <label>{w("ticket")}<input name="ticket" defaultValue={ticket} type="number" min={1} max={2147483647} required /></label>
        <AmountInput w={w} />
      </> : action.kind === "verify" ? <>
        <label>{w("tx")}<input name="tx" pattern={transactionPattern} maxLength={64} required autoComplete="off" /></label>
        <label>{w("log")}<input name="log" type="number" min={0} max={2147483647} required /></label>
      </> : <label>{w("reason")}<input name="reason" maxLength={160} required /></label>}
      <label>{w("password")}<input name="password" type="password" autoComplete="current-password" required maxLength={128} /></label>
    </fieldset>
    {error && <p role="alert" className="down">{error}</p>}
    <div className="wallet-links"><button className="primary" disabled={busy}>{w("confirm")}</button>
      <button className="outline" type="button" disabled={busy} onClick={close}>{w("cancel")}</button></div>
  </form>;
}

function RealAdmin({ owner }: { owner: string }) {
  const t = useT(), w = realFundingText(t);
  const [params] = useSearchParams();
  const ticket = params.get("ticket") ?? "";
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState<Action | undefined>(() => ticket ? { kind: "begin" } : undefined);
  const [saved, setSaved] = useState(false);
  const query = useQuery({ queryKey: ["exchange", "real-funding-admin", owner, offset], retry: false,
    queryFn: async ({ signal }) => (await api.get<Queue>(adminPath, { params: { offset }, signal })).data });
  const data = query.data;
  const select = (next: Action) => { setSaved(false); setAction(next); };
  return <section className="wallet nile-history">
    <h1>{w("title")}</h1>
    <p>{w("network")} · {w("noTrading")}</p>
    {!data ? <Loading retry={query.isError ? query.refetch : undefined} /> :
      !data.enabled ? <p>{w("closed")}</p> : <>
        {saved && <p role="status">{w("saved")}</p>}
        {action ? <ReviewForm key={action.kind === "begin" ? "begin" : action.kind + action.row.id}
          action={action} ticket={ticket} w={w} close={() => setAction(undefined)}
          saved={() => { setSaved(true); setAction(undefined); void query.refetch(); }} /> :
          <div><button className="primary" onClick={() => select({ kind: "begin" })}>{w("begin")}</button></div>}
        <Records items={data.items} w={w} actions={row => <div className="wallet-links">
          {row.kind === "withdrawal" && row.state === "pending" && <>
            <button className="outline" onClick={() => select({ kind: "approve", row })}>{w("approve")}</button>
            <button className="outline" onClick={() => select({ kind: "reject", row })}>{w("reject")}</button>
          </>}
          {(row.kind === "deposit" && row.state === "pending" || row.kind === "withdrawal" && row.state === "approved") &&
            <button className="outline" onClick={() => select({ kind: "verify", row })}>
              {w(row.kind === "deposit" ? "verify" : "verifyPayout")}
            </button>}
        </div>} />
        <div className="wallet-links">
          {offset > 0 && <button className="outline" onClick={() => setOffset(Math.max(0, offset - 25))}>{w("previous")}</button>}
          {data.next != null && <button className="outline" onClick={() => setOffset(data.next!)}>{w("next")}</button>}
        </div>
      </>}
  </section>;
}

export default function RealFundingAdmin() {
  return <Protected>{({ user }) => user.is_admin ? <RealAdmin owner={user.id} /> :
    <Navigate to={pages.account} replace />}</Protected>;
}
