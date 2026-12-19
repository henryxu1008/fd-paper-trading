import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconBook, IconKey, IconWebhook } from "@tabler/icons-react";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { Protected } from "./Wallet";
import { utc } from "./format";
import { localError, useT } from "./language";
import { developerText } from "./locales/developer";
import { mobileText } from "./locales/mobile";
import type { Portfolio } from "./types";
import "./developer.css";

type Key = {
  id: string; name: string; prefix: string; scope: "read" | "trade";
  created_at: number; expires_at: number; revoked_at: number | null;
};
type Hook = {
  id: string; created_at: number; delivered: number; failed: number; attempts: number;
  next_attempt: number | null; last_status: number | null; last_event_at: number | null; last_event_id: string | null;
};
type Operation = { kind: "issued" } | { kind: "revoke"; key: Key }
  | { kind: "createHook"; endpoint: string } | { kind: "stopHook"; id: string };
const base = "/exchange/developer/";
const repo = "https://github.com/henryxu1008/fd-paper-trading/";
const timestamp = (time: number | null) => time == null ? "—" : utc(time, true) + " UTC";

function CredentialDialog({ op, email, close }: { op: Operation; email: string; close: () => void }) {
  const t = useT(), w = developerText(t);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [secret, setSecret] = useState("");
  const [copy, setCopy] = useState<"copy" | "copied" | "manual">("copy");
  const [requestId] = useState(() => crypto.randomUUID());
  const [uncertain, setUncertain] = useState<{ name: string; days: number; scope: string }>();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const params = uncertain ?? { name: String(data.get("name")).trim(), scope: data.has("trade") ? "trade" : "read",
      days: Number(data.get("days")) };
    const password = data.get("current_password");
    (form.elements.namedItem("current_password") as HTMLInputElement).value = "";
    const token = useAuth.getState().token;
    setBusy(true);
    setError("");
    try {
      // Keep both the password and one-time credential out of mutation caches.
      const config = { timeout: 12000 };
      if (op.kind === "revoke" || op.kind === "stopHook") {
        const path = op.kind === "revoke" ? "keys/" + op.key.id : "webhooks/" + op.id;
        await api.post(base + path + "/revoke", { password }, config);
        return close();
      }
      const response = op.kind === "issued"
        ? await api.post(base + "keys", { request_id: requestId, password, ...params }, config)
        : await api.post(base + "webhooks", { request_id: requestId, password, url: op.endpoint }, config);
      if (token !== useAuth.getState().token) return;
      if (!response.data.secret) setError(w("lost"));
      else setSecret(response.data.secret);
    } catch (err) {
      const response = (err as { response?: { status: number; data?: { error?: { code?: string } } } }).response;
      if (!response || response.status >= 500) {
        setUncertain(params);
        setError(w("unknown"));
      } else if (response.data?.error?.code === "developer_limit") setError(w("limit"));
      else if (response.status === 409 && op.kind === "createHook") setError(w("lost"));
      else setError(localError(err, t));
    } finally { setBusy(false); }
  }

  return <Dialog title={w(op.kind)} busy={busy || !!secret} close={close}>
    {secret ? <div className="money-form">
      <p>{w("once")}</p>
      <textarea className="access-secret" readOnly spellCheck={false} autoComplete="off"
        aria-label={w(op.kind === "issued" ? "secret" : "hookSecret")} rows={3} value={secret} onFocus={e => e.target.select()} />
      <button className="outline" onClick={async () => {
        try { await navigator.clipboard.writeText(secret); setCopy("copied"); }
        catch { setCopy("manual"); }
      }}>{w(copy)}</button>
      <button className="primary" onClick={close}>{w("saved")}</button>
    </div> : <form className="money-form credential-form" onSubmit={submit}>
      {op.kind === "issued" && <>
        <label>{w("name")}<input name="name" autoComplete="off" required maxLength={48} readOnly={!!uncertain} pattern=".*\S.*" /></label>
        <label>{w("expiry")}<select name="days" defaultValue="30" disabled={!!uncertain}>
          {[7, 30, 90].map(d => <option key={d} value={d}>{d} {w("days")}</option>)}
        </select></label>
        <p>{w("read")} · {w("keyGuide")}</p>
        <label className="scope-check"><input type="checkbox" name="trade" disabled={!!uncertain} />{w("risk")}</label>
      </>}
      {op.kind === "revoke" && <><strong>{op.key.name} · {op.key.prefix}…</strong><p>{w("unusable")}</p></>}
      {op.kind === "createHook" && <><code>{op.endpoint}</code><p>{w("hookWarning")}</p></>}
      {op.kind === "stopHook" && <p>{w("stop")}</p>}
      <CurrentPassword email={email} />
      {error && <p role="alert" className="down">{error}</p>}
      <button className="primary" disabled={busy}>{w("confirm")}</button>
    </form>}
  </Dialog>;
}

function Delivery({ hook }: { hook: Hook }) {
  const w = developerText(useT());
  return <dl className="hook-status" aria-label={w("progress")}>
    <div><dt>{w("sent")}</dt><dd className="up">{hook.delivered}</dd></div>
    <div><dt>{w("failed")}</dt><dd className={hook.failed ? "down" : ""}>{hook.failed}</dd></div>
    <div><dt>{w("attempt")}</dt><dd>{hook.attempts}</dd></div>
    <div><dt>{w("status")}</dt><dd>{hook.last_status ?? "—"}</dd></div>
    <div><dt>{w("last")}</dt><dd>{timestamp(hook.last_event_at)}</dd></div>
    <div><dt>{w("retry")}</dt><dd>{timestamp(hook.next_attempt)}</dd></div>
    <div><dt>{w("event")}</dt><dd>{hook.last_event_id || "—"}</dd></div>
  </dl>;
}

function Workspace({ user }: { user: Portfolio["user"] }) {
  const t = useT(), w = developerText(t), m = mobileText(t);
  const [op, setOp] = useState<Operation>();
  const prefix = ["exchange", "portfolio", "developer", user.id];
  const options = { gcTime: 0, retry: false, refetchInterval: 15000 };
  const keys = useQuery({ ...options, queryKey: [...prefix, "keys"],
    queryFn: async () => (await api.get<{ keys: Key[]; now: number; limit: number }>(base + "keys")).data });
  const hooks = useQuery({ ...options, queryKey: [...prefix, "hooks"],
    queryFn: async () => (await api.get<{ enabled: boolean; endpoint: string; webhook: Hook | null }>(base + "webhooks")).data });
  const hook = hooks.data?.webhook;
  const now = keys.data?.now ?? 0;
  const active = keys.data?.keys.filter(k => !k.revoked_at && k.expires_at > now).length ?? 0;
  const port = location.port || "38981";
  return <section className="wallet access-page">
    <div className="page-top"><h1>{m("developer")}</h1><span>{m("device")}</span></div>
    <div className="access-grid">
      <section className="panel">
        <header><h2><IconKey />{w("key")} {keys.data && <small>{active} / {keys.data.limit}</small>}</h2>
          <button className="primary" disabled={!keys.data || active >= keys.data.limit}
            onClick={() => setOp({ kind: "issued" })}>{w("issued")}</button></header>
        <p>{w("keyGuide")}</p>
        {keys.error && <p role="alert">{localError(keys.error, t)}</p>}
        {keys.data && active >= keys.data.limit && <p>{w("limit")}</p>}
        {keys.data?.keys.length === 0 && <p className="empty">{w("empty")}</p>}
        {keys.data?.keys.map(key => {
          const state = key.revoked_at ? "revoked" : key.expires_at <= now ? "expired" : "active";
          return <article key={key.id}>
            <header><strong>{key.name}</strong><span className={state === "active" ? "up" : ""}>{w(state)}</span></header>
            <p><code>{key.prefix}…</code> · {w(key.scope)}</p>
            <p>{w("created")} {timestamp(key.created_at)}<br />{w("expires")} {timestamp(key.expires_at)}</p>
            {state === "active" && <button className="text-action" onClick={() => setOp({ kind: "revoke", key })}>{w("revoke")}</button>}
          </article>;
        })}
      </section>
      <section className="panel">
        <header><h2><IconWebhook />{m("hook")}</h2>
          {hook ? <button className="outline" onClick={() => setOp({ kind: "stopHook", id: hook.id })}>{w("stopHook")}</button>
            : <button className="outline" disabled={!hooks.data?.enabled} onClick={() =>
              hooks.data && setOp({ kind: "createHook", endpoint: hooks.data.endpoint })}>{w("createHook")}</button>}
        </header>
        {hooks.error && <p role="alert">{localError(hooks.error, t)}</p>}
        {hooks.data && <>
          <p>{w("hookWarning")}</p><code>{hooks.data.endpoint}</code>
          {!hooks.data.enabled && <p>{w("noKey")}</p>}
          {hook ? <Delivery hook={hook} /> : <p>{w("noHook")}</p>}
          <p>{w("verify")}</p>
        </>}
        <a className="text-action" href={repo + "blob/main/docs/paper-exchange/webhooks.md"} target="_blank" rel="noreferrer">{w("webdocs")} ↗</a>
      </section>
      <section className="panel access-guide">
        <header><h2><IconBook />{w("guide")}</h2>
          <a className="text-action" target="_blank" rel="noreferrer" href={repo + "blob/main/docs/paper-exchange/developer.md"}>API ↗</a>
          <a className="text-action" target="_blank" rel="noreferrer" href={repo + "tree/main/sdk/python"}>Python SDK ↗</a>
        </header>
        <p>{w("base")} · <code>http://127.0.0.1:{port}/api/v1{base}</code></p>
        {["38981", "39081", "39181"].includes(port) && <><p>{w("code")}</p>
        <pre>{`import os
from fd_paper_sdk import PaperClient

key = os.environ["FD_PAPER_KEY"]
with PaperClient(
    key, port=${port}
) as client:
    print(client.portfolio()["equity"])`}</pre></>}
      </section>
    </div>
    {op && <CredentialDialog email={user.email} op={op} close={() => {
      setOp(undefined);
      void keys.refetch();
      void hooks.refetch();
    }} />}
  </section>;
}

export default function Developer() {
  return <Protected>{wallet => <Workspace key={wallet.user.id} user={wallet.user} />}</Protected>;
}
