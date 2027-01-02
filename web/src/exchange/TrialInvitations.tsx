import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { amount, utc } from "./format";
import { ManualInvites } from "./ManualInvites";
import { usePublicSignup } from "./TrialProvider";
import { errorCode, localError, useT } from "./language";
import { trialText } from "./locales/trial";
import { CurrentPassword } from "./PasswordForm";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Table } from "./Wallet";

const endpoint = "/exchange/admin/trial/invitations";
export const invitationsKey = (owner: string) => ["exchange", "portfolio", "admin", owner, "trial-invitations"];
type Invitation = {
  id: string; email: string | null; created_at: number; expires_at: number;
  delivery: "manual" | "email"; initial_usdt: number;
  batch: string | null; login_at?: number | null; funded_at?: number | null; first_order_at?: number | null;
  status: "pending" | "expired" | "used" | "revoked";
};
type Batch = {
  batch: string; invited: number; verified: number; logged_in: number; funded: number; first_order: number;
};
type Invitations = { items: Invitation[]; has_more: boolean; limit: number | null; registered: number; pending: number; batches: Batch[]; email_delivery: boolean };
const steps = [
  ["invited", "invited"], ["verified", "activated"], ["logged_in", "signedIn"],
  ["funded", "funded"], ["first_order", "firstOrder"],
] as const;

function Funnel({ groups, batch, filter }: { groups: Batch[]; batch: string; filter: (value: string) => void }) {
  const w = trialText(useT());
  const rows = groups.filter(row => !batch || row.batch === batch);
  const totals = steps.map(([key]) => rows.reduce((sum, row) => sum + row[key], 0));
  const invited = totals[0];
  return <div className="trial-funnel" role="group" aria-label={w("funnel")}>
    <div>
      <label>{w("batch")}<select value={batch} onChange={e => filter(e.target.value)}>
        <option value="">{w("allBatches")}</option>
        {groups.map(row => <option key={row.batch} value={row.batch}>{row.batch}</option>)}
      </select></label>
      <span>{w("conversion")} <b>{invited ? (totals[4] / invited * 100).toFixed(1) + "%" : "—"}</b></span>
    </div>
    <ol>{steps.map(([key, label], index) => <li key={key}>
      <span>{w(label)}</span><b>{totals[index]}</b>
      <span aria-hidden="true"><i style={{ width: (invited ? totals[index] / invited * 100 : 0) + "%" }} /></span>
    </li>)}</ol>
    <small>{w("funnelHelp")}</small>
  </div>;
}
type Action = { kind: "invite" } | { kind: "resend" | "revoke"; item: Invitation };

function BatchField({ batch, groups }: { batch: string; groups: Batch[] }) {
  const w = trialText(useT());
  return <>
    <label>{w("batch")}
      <input name="batch" maxLength={40} defaultValue={batch} placeholder="default" list="trial-batches"
        aria-describedby="batch-hint" pattern="[a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿_\-]*" autoComplete="off" />
    </label>
    <datalist id="trial-batches">{groups.map(row => <option value={row.batch} key={row.batch} />)}</datalist>
    <small id="batch-hint">{w("batchHelp")}</small>
  </>;
}

function Contact({ item }: { item: Invitation }) {
  const w = trialText(useT());
  return <>{item.email ?? w("unbound")}{item.delivery === "manual" && <small> · #{item.id.slice(0, 8)}</small>}</>;
}

function InvitationDialog({ action, admin, close, complete, batch, groups }: {
  batch: string; groups: Batch[];
  action: Action;
  admin: string; close: () => void; complete: (uncertain: boolean) => void;
}) {
  const t = useT(), w = trialText(t);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);
  const revoke = action.kind === "revoke";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current) return;
    const fields = new FormData(event.currentTarget);
    const current_password = fields.get("current_password");
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      // Keep credentials out of the mutation cache. A replay would replace the first invitation.
      const config = { signal: controller.signal, timeout: 15000 };
      if (revoke) {
        await api.post(endpoint + "/" + encodeURIComponent(action.item.id) + "/revoke", { current_password }, config);
      } else {
        const email = action.kind === "invite" ? String(fields.get("email")).trim().toLowerCase() : action.item.email;
        const selected = String(fields.get("batch") || "").trim().toLowerCase();
        await api.post(endpoint, { email, current_password, ...(selected ? { batch: selected } : {}) }, config);
      }
      if (!controller.signal.aborted) complete(false);
    } catch (err) {
      if (controller.signal.aborted) return;
      if (!errorCode(err)) complete(true);
      else setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  return <Dialog title={w(action.kind)} busy={busy} close={close}>
    <form className="money-form credential-form" onSubmit={submit}>
      {action.kind === "invite" ? <label>{t("邮箱", "Email")}
        <input type="email" name="email" required maxLength={254} autoComplete="off" disabled={busy} />
      </label> : <strong><Contact item={action.item} /></strong>}
      {action.kind === "invite" && <BatchField batch={batch} groups={groups} />}
      <p>{w(revoke ? "revokeHint" : "inviteHint")}</p>
      <CurrentPassword email={admin} admin />
      {error && <div role="alert" className="down">{error}</div>}
      <button className="primary" disabled={busy}>
        {busy ? t("处理中…", "Working…") : w(revoke ? "revoke" : "send")}
      </button>
    </form>
  </Dialog>;
}

export function TrialInvitations({ admin, refresh }: { admin: Portfolio["user"]; refresh: () => void }) {
  const t = useT(), w = trialText(t);
  const publicSignup = usePublicSignup();
  const [action, setAction] = useState<Action | { kind: "manual" }>();
  const [batch, setBatch] = useState("");
  const [page, setPage] = useState(1);
  const [expanded, setExpanded] = useState(false);
  const [notice, setNotice] = useState<"revokedDone" | "inviteDone" | "uncertain">();
  const query = useQuery({
    queryKey: [...invitationsKey(admin.id), batch, page], gcTime: 0, retry: false,
    queryFn: async ({ signal }) => (await api.get<Invitations>(endpoint, { signal, timeout: 10000, params: { batch: batch || undefined, ...(page > 1 ? { page } : {}) } })).data,
  });
  const { data } = query;
  // A background refresh failure must not unmount a one-time set of codes.
  if (!data) return <Loading retry={query.isError ? refresh : undefined} />;
  const available = data.limit === null ? Infinity : Math.max(0, data.limit - data.registered - data.pending);
  const full = !available;
  const open = (next: Action | { kind: "manual" }) => { setNotice(undefined); setAction(next); };
  const close = () => { setAction(undefined); refresh(); };
  return <section className="trial-invites" aria-label={w("invites")}>
    <div className="page-top">
      <h2>{w("invites")}</h2>
      <div className="trial-actions">
        {data.email_delivery !== false && <button className="outline" disabled={full || query.isFetching}
          onClick={() => open({ kind: "invite" })}>{w("invite")}</button>}
        <button className="primary" disabled={full || query.isFetching}
          onClick={() => open({ kind: "manual" })}>{w("generate")}</button>
      </div>
    </div>
    {publicSignup ? <small>{w("publicAdmin")}</small> : data.email_delivery === false && <small>{w("manualOnly")}</small>}
    {query.isError && <p className="down" role="alert">{w("uncertain")}</p>}
    <Funnel groups={data.batches ?? []} batch={batch} filter={value => { setBatch(value); setPage(1); }} />
    <details open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>{data.limit !== null && <>{w("limit")} <b>{data.limit}</b> · </>}{w("registered")} <b>{data.registered}</b> · {w("pending")} <b>{data.pending}</b></summary>
      {(page > 1 || data.has_more) && <div className="trial-actions">
        <button className="outline" disabled={page === 1 || query.isFetching}
          onClick={() => setPage(page - 1)}>{w("previousPage")}</button>
        <span>{page}</span>
        <button className="outline" disabled={!data.has_more || query.isFetching}
          onClick={() => setPage(page + 1)}>{w("nextPage")}</button>
      </div>}
      {!data.items.length ? <p className="empty">{w("noInvites")}</p> :
        <Table columns={[t("邮箱", "Email"), w("batch"), w("delivery"), w("funds"), t("状态", "Status"), w("milestone"), w("expires") + " (UTC)", t("操作", "Actions")]}
          rows={data.items.map(item => ({ key: item.id, cells: [
            <Contact item={item} />, item.batch ?? w("bootstrap"), item.delivery === "manual" ? w("hand") : t("邮箱", "Email"),
            amount(item.initial_usdt), w(item.status),
            item.first_order_at ? w("firstOrder") : item.funded_at ? w("funded") :
              item.login_at ? w("signedIn") : item.status === "used" ? w("activated") : "—",
            utc(item.expires_at, true),
            item.status === "used" ? "—" : <div className="operator-user">
              {item.delivery !== "manual" && data.email_delivery !== false && item.email &&
                <button className="text-action" disabled={query.isFetching || (full && item.status !== "pending")}
                  onClick={() => open({ kind: "resend", item })}>{w("resend")}</button>}
              {item.status === "pending" && <button className="text-action" disabled={query.isFetching}
                onClick={() => open({ kind: "revoke", item })}>{w("revoke")}</button>}
            </div>,
          ] }))} />}
    </details>
    {notice && <p role={notice === "uncertain" ? "alert" : "status"}
      className={notice === "uncertain" ? "down" : "up"}>{w(notice)}</p>}
    {action?.kind === "manual" ? <ManualInvites endpoint={endpoint} admin={admin.email} available={available} close={close}
      uncertain={() => { setNotice("uncertain"); close(); }}>
      <BatchField batch={batch} groups={data.batches ?? []} />
    </ManualInvites> : action && <InvitationDialog action={action} admin={admin.email} close={close} batch={batch} groups={data.batches ?? []}
      complete={uncertain => {
        setNotice(uncertain ? "uncertain" : action.kind === "revoke" ? "revokedDone" : "inviteDone");
        close();
      }} />}
  </section>;
}
