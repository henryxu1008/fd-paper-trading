import { useRef, useState } from "react";
import { IconAdjustments } from "@tabler/icons-react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { errorCode, useT } from "./language";
import { mobileText } from "./locales/mobile";
import type { NotificationPreferences } from "./types";

const minutes = (time: string) => {
  const [hour, minute] = time.split(":").map(Number);
  return hour * 60 + minute;
};
const clock = (n: number) => [Math.floor(n / 60), n % 60].map(x => String(x).padStart(2, "0")).join(":");

function edit(p: NotificationPreferences) {
  return { revision: p.revision, categories: p.categories, quiet: p.quiet_start != null,
    from: clock(p.quiet_start ?? 22 * 60), to: clock(p.quiet_end ?? 7 * 60) };
}

export function NotificationSettings({ owner, preferences }: { owner: string; preferences: NotificationPreferences }) {
  const t = useT(), w = mobileText(t);
  const { walletFailed, refresh } = useExchange();
  const [draft, setDraft] = useState<ReturnType<typeof edit>>();
  const [saved, setSaved] = useState<NotificationPreferences>();
  const [error, setError] = useState<"conflict" | "saveError">();
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const latest = saved && saved.revision > preferences.revision ? saved : preferences;
  const form = draft ?? edit(latest);
  const stale = form.revision !== latest.revision;
  const invalid = form.quiet && (!form.from || !form.to || form.from === form.to);
  const labels = { trade: t("成交", "Fills"), price: t("到价", "Price"),
    risk: t("风险", "Risk"), option: t("期权", "Options") };
  function patch(change: Partial<typeof form>) {
    setError(undefined);
    setDraft({ ...form, ...change });
  }
  async function save() {
    if (busy || sending.current || !draft || stale || invalid || walletFailed || error === "conflict") return;
    sending.current = true;
    setBusy(true);
    try {
      const update: NotificationPreferences = { revision: form.revision, categories: form.categories,
        quiet_start: form.quiet ? minutes(form.from) : null, quiet_end: form.quiet ? minutes(form.to) : null };
      const { data } = await api.put<NotificationPreferences>("/exchange/messages/preferences",
        { owner, ...update }, { timeout: 10000 });
      setSaved(data);
      setDraft(undefined);
      setError(undefined);
    } catch (err) {
      setError(errorCode(err) === "preferences_changed" ? "conflict" : "saveError");
    } finally {
      sending.current = false;
      setBusy(false);
      refresh();
    }
  }
  return <section className="panel" aria-label={w("filters")}>
    <h2><IconAdjustments />{w("filters")}</h2>
    <p>{w("filterHint")}</p>
    <fieldset disabled={busy} className="notification-filters">
      {(Object.keys(labels) as (keyof typeof labels)[]).map(category =>
        <label key={category}><input type="checkbox" checked={form.categories.includes(category)}
          onChange={e => patch({ categories: e.target.checked ? [...form.categories, category] :
            form.categories.filter(c => c !== category) })} />{labels[category]}</label>)}
      <label className="notification-quiet"><input type="checkbox" checked={form.quiet}
        onChange={e => patch({ quiet: e.target.checked })} />{w("quiet")}</label>
      {form.quiet && <>
        <label>{w("from")}<input type="time" value={form.from} onChange={e => patch({ from: e.target.value })} /></label>
        <label>{w("to")}<input type="time" value={form.to} onChange={e => patch({ to: e.target.value })} /></label>
      </>}
    </fieldset>
    {form.quiet && <small>{w("overnight")}</small>}
    {invalid && <span role="alert" className="down">{w("invalidRange")}</span>}
    {stale || error === "conflict" ? <>
      <span role="alert">{w("conflict")}</span>
      <button className="outline" disabled={busy} onClick={() => {
        setDraft(undefined); setError(undefined); refresh();
      }}>{w("latest")}</button>
    </> : <>
      {error && <span role="alert" className="down">{w(error)}</span>}
      {!draft && saved?.revision === latest.revision && <span role="status">{w("saved")}</span>}
      <button className="primary" disabled={busy || !draft || walletFailed || invalid}
        onClick={() => void save()}>{w("save")}</button>
    </>}
  </section>;
}
