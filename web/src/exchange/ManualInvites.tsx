import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { IconCopy, IconLink } from "@tabler/icons-react";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { amount, utc } from "./format";
import { errorCode, localError, useT } from "./language";
import { trialText } from "./locales/trial";
import { CurrentPassword } from "./PasswordForm";

type ManualItem = {
  id: string; email: string | null; code: string; expires_at: number; initial_usdt: number; batch: string;
};

const registrationLink = (item: ManualItem) => window.location.origin + "/register#invite=" + item.code;

function Receipt({ items, close }: { items: ManualItem[]; close: () => void }) {
  const w = trialText(useT());
  const [copied, setCopied] = useState("");
  const [fallback, setFallback] = useState("");
  const manual = useRef<HTMLTextAreaElement>(null);
  const attempt = useRef(0);
  useEffect(() => {
    if (fallback) {
      manual.current?.focus();
      manual.current?.select();
    }
  }, [fallback]);

  async function copy(id: string, value: string) {
    const step = ++attempt.current;
    setCopied("");
    setFallback("");
    try {
      await navigator.clipboard.writeText(value);
      if (step === attempt.current) setCopied(id);
    } catch {
      if (step === attempt.current) setFallback(value);
    }
  }

  const buttons = (item?: ManualItem) => {
    const selection = item ? [item] : items;
    const id = item?.id ?? "all";
    return <div className="trial-actions">
      <button className="outline" aria-label={w(item ? "copyCode" : "copyCodes")}
        onClick={() => void copy(id + "-code", selection.map(i => i.code).join("\n"))}>
        <IconCopy size={16} />{w(item ? "copyCode" : "copyCodes")}{copied === id + "-code" && <span role="status">{w("copied")}</span>}
      </button>
      <button className="outline" aria-label={w(item ? "copyLink" : "copyLinks")}
        onClick={() => void copy(id + "-link", selection.map(registrationLink).join("\n"))}>
        <IconLink size={16} />{w(item ? "copyLink" : "copyLinks")}{copied === id + "-link" && <span role="status">{w("copied")}</span>}
      </button>
    </div>;
  };
  const first = items[0];
  return <Dialog title={w("generated") + " · " + items.length} close={close} busy>
    <div className="money-form trial-receipt">
      <p>{w("once")}</p>
      <p><b>{first.batch} · {amount(first.initial_usdt)} USDT</b><br />{w("expires")} · {utc(first.expires_at, true)} UTC</p>
      {items.length > 1 && buttons()}
      {fallback && <label>{w("fallback")}
        <textarea ref={manual} rows={3} readOnly spellCheck={false} value={fallback} onFocus={event => event.currentTarget.select()} />
      </label>}
      <ol>{items.map((item, index) => <li key={item.id}>
        <strong>{index + 1}. {item.email ?? w("unbound")} · #{item.id.slice(0, 8)}</strong>
        <code dir="ltr">{item.code}</code>
        {buttons(item)}
      </li>)}</ol>
      <button className="primary" onClick={close}>{w("saveDone")}</button>
    </div>
  </Dialog>;
}

function inRange(value: string, max: number) {
  return /^[1-9]\d*$/.test(value) && Number(value) <= max;
}

export function ManualInvites({ endpoint, admin, available, children, close, uncertain }: {
  endpoint: string; admin: string; available: number; children: ReactNode; close: () => void; uncertain: () => void;
}) {
  const t = useT(), w = trialText(t);
  const [bound, setBound] = useState(false);
  const [list, setList] = useState("");
  const [count, setCount] = useState("1");
  const [days, setDays] = useState("1");
  const [funds, setFunds] = useState("10000");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [items, setItems] = useState<ManualItem[]>();
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  const max = Math.min(50, available);
  const emails = bound ? list.split(/[,，;\n]/).map(value => value.trim().toLowerCase()).filter(Boolean) : [];
  const quantity = bound ? String(emails.length) : count;
  const validEmails = new Set(emails).size === emails.length &&
    emails.every(email => email.length <= 254 && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email));
  const valid = validEmails && inRange(quantity, max) && inRange(days, 30) && inRange(funds, 1_000_000);

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || request.current) return;
    const fields = new FormData(event.currentTarget);
    const batch = String(fields.get("batch") ?? "").trim().toLowerCase();
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      // This one-time response and the password must never enter a cache or a replay queue.
      const { data } = await api.post<{ items: ManualItem[] }>(endpoint + "/manual", {
        current_password: fields.get("current_password"), count: Number(quantity),
        ...(bound ? { emails } : {}), ...(batch ? { batch } : {}),
        valid_days: Number(days), initial_usdt: Number(funds),
      }, { signal: controller.signal, timeout: 15000 });
      if (controller.signal.aborted) return;
      const rows = data?.items;
      if (!Array.isArray(rows) || rows.length !== Number(quantity) ||
          new Set(rows.map(i => i.code.toLowerCase())).size !== rows.length ||
          rows.some(i => typeof i.id !== "string" || !/^[a-f0-9]{32}$/i.test(i.code) || !Number.isSafeInteger(i.expires_at) ||
            i.expires_at <= 0 || i.expires_at >= 8.64e12 || i.initial_usdt !== Number(funds))) {
        uncertain();
        return;
      }
      setItems(rows);
    } catch (err) {
      if (controller.signal.aborted) return;
      if (!errorCode(err)) uncertain();
      else setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  if (items) return <Receipt items={items} close={close} />;
  return <Dialog title={w("manual")} busy={busy} close={close}>
    <form className="money-form credential-form trial-manual" onSubmit={generate}>
      <p>{w("manualHint")}</p>
      <div className="trial-pair">
        <label>{w("recipient")}<select value={bound ? "email" : "open"} disabled={busy}
          onChange={e => setBound(e.target.value === "email")}>
          <option value="open">{w("unbound")}</option>
          <option value="email">{w("bind")}</option>
        </select></label>
        <label>{w("count")}<input value={quantity} readOnly={bound} disabled={busy}
          type="number" min="1" max={max} inputMode="numeric" required aria-describedby="trial-limit"
          onChange={e => setCount(e.target.value)} /></label>
      </div>
      <small id="trial-limit">{w("maxCount").replace("{max}", String(max))}</small>
      {bound && <>
        <label>{w("emails")}<textarea rows={3} spellCheck={false} autoComplete="off" required disabled={busy}
          maxLength={50 * 260} value={list} onChange={e => setList(e.target.value)} aria-describedby="trial-email-hint" /></label>
        <small id="trial-email-hint">{w("emailLines")}</small>
        {!validEmails && <div role="alert" className="down">{w("trial_invalid_batch")}</div>}
      </>}
      <div className="trial-pair">
        <label>{w("validity")}<input type="number" min="1" max="30" inputMode="numeric" required disabled={busy}
          value={days} onChange={e => setDays(e.target.value)} /></label>
        <label>{w("funds")}<input type="number" min="1" max="1000000" inputMode="numeric" required disabled={busy}
          value={funds} onChange={e => setFunds(e.target.value)} /></label>
      </div>
      <small>{w("fundsHint")}</small>
      {children}
      <CurrentPassword email={admin} admin />
      {error && <div role="alert" className="down">{error}</div>}
      <button className="primary" disabled={!valid || busy}>{busy ? t("处理中…", "Working…") : w("generate") + " × " + quantity}</button>
    </form>
  </Dialog>;
}
