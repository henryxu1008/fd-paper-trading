import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import { errorCode, localError, useT } from "./language";
import { trialText } from "./locales/trial";
import { CurrentPassword } from "./PasswordForm";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Table } from "./Wallet";

const endpoint = "/exchange/admin/trial/invitations";
export const invitationsKey = (owner: string) => ["exchange", "portfolio", "admin", owner, "trial-invitations"];
type Invitation = {
  id: string; email: string; created_at: number; expires_at: number;
  status: "pending" | "expired" | "used" | "revoked";
};
type Invitations = { items: Invitation[]; limit: number; registered: number; pending: number };
type Action = { kind: "invite" } | { kind: "resend" | "revoke"; item: Invitation };

function InvitationDialog({ action, admin, close, complete }: {
  action: Action; admin: string; close: () => void; complete: (uncertain: boolean) => void;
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
        await api.post(endpoint, { email, current_password }, config);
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
      </label> : <strong>{action.item.email}</strong>}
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
  const [action, setAction] = useState<Action>();
  const [notice, setNotice] = useState<"revokedDone" | "inviteDone" | "uncertain">();
  const query = useQuery({
    queryKey: invitationsKey(admin.id), gcTime: 0, retry: false,
    queryFn: async ({ signal }) => (await api.get<Invitations>(endpoint, { signal, timeout: 10000 })).data,
  });
  const { data } = query;
  if (query.isError || !data) return <Loading retry={query.isError ? refresh : undefined} />;
  const full = data.registered + data.pending >= data.limit;
  const open = (next: Action) => { setNotice(undefined); setAction(next); };
  const close = () => { setAction(undefined); refresh(); };
  return <section className="trial-invites" aria-label={w("invites")}>
    <div className="page-top">
      <h2>{w("invites")}</h2>
      <button className="primary" disabled={full || query.isFetching} onClick={() => open({ kind: "invite" })}>
        {w("invite")}
      </button>
    </div>
    <details>
      <summary>{w("limit")} <b>{data.limit}</b> · {w("registered")} <b>{data.registered}</b> · {w("pending")} <b>{data.pending}</b></summary>
      {!data.items.length ? <p className="empty">{w("noInvites")}</p> :
        <Table columns={[t("邮箱", "Email"), t("状态", "Status"), w("expires") + " (UTC)", t("操作", "Actions")]}
          rows={data.items.map(item => ({ key: item.id, cells: [
            item.email, w(item.status), utc(item.expires_at, true),
            item.status === "used" ? "—" : <div className="operator-user">
              <button className="text-action" disabled={query.isFetching || (full && item.status !== "pending")}
                onClick={() => open({ kind: "resend", item })}>{w("resend")}</button>
              {item.status === "pending" && <button className="text-action" disabled={query.isFetching}
                onClick={() => open({ kind: "revoke", item })}>{w("revoke")}</button>}
            </div>,
          ] }))} />}
    </details>
    {notice && <p role={notice === "uncertain" ? "alert" : "status"}
      className={notice === "uncertain" ? "down" : "up"}>{w(notice)}</p>}
    {action && <InvitationDialog action={action} admin={admin.email} close={close}
      complete={uncertain => {
        setNotice(uncertain ? "uncertain" : action.kind === "revoke" ? "revokedDone" : "inviteDone");
        close();
      }} />}
  </section>;
}
