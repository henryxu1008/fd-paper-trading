import { useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import { localError, productLabel, sideLabel, useT } from "./language";
import { journalText } from "./locales/journal";
import { net, statusLabel } from "./TradeReport";
import type { Product, Side } from "./types";
import { Loading } from "./ui";
import "./journal.css";

export const emotions = ["calm", "confident", "anxious", "impulsive", "frustrated"] as const;
export type Emotion = typeof emotions[number];
export interface JournalItem {
  order_id: string; symbol: string; product: Product; side: Side; status: keyof typeof statusLabel;
  realized_pnl: string | null; created_at: number; updated_at: number | null;
  notes: string; tags: string[]; rating: number | null; emotion: Emotion | null; version: string | null;
}
export type Change = "saved" | "deleted";
type Props = { owner: string; orderId: string; close: (result?: Change) => void };

export function validJournalTag(value: string) {
  return value.length > 0 && Array.from(value).length <= 20 && !/[\p{Cc}\p{Cf}\p{Cs},、]/u.test(value);
}

export function JournalDialog({ owner, orderId, close }: Props) {
  const t = useT(), w = journalText(t);
  const url = "/exchange/journal/" + encodeURIComponent(orderId);
  const query = useQuery({
    queryKey: ["exchange", "portfolio", "journal-entry", owner, orderId],
    queryFn: async ({ signal }) => (await api.get<JournalItem>(url, { signal, timeout: 12000 })).data,
    retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  if (!query.data) return <Dialog title={w("title")} close={close}>
    {isAxiosError(query.error) && query.error.response?.status === 404 ? <p role="alert">{w("missing")}</p>
      : <Loading retry={query.isError ? () => void query.refetch() : undefined} />}
  </Dialog>;
  return <Editor owner={owner} initial={query.data} url={url} close={close} />;
}

function Editor({ owner, initial, url, close }: Pick<Props, "owner" | "close"> & { initial: JournalItem; url: string }) {
  const t = useT(), w = journalText(t);
  const cache = useQueryClient();
  // A refresh must never rebase an in-progress edit on an unseen revision.
  const [version, setVersion] = useState(initial.version);
  const [notes, setNotes] = useState(initial.notes);
  const [tags, setTags] = useState(initial.tags.join(", "));
  const [rating, setRating] = useState(initial.rating?.toString() ?? "");
  const [emotion, setEmotion] = useState(initial.emotion ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [removing, setRemoving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [latest, setLatest] = useState<JournalItem>();

  async function compare() {
    setBusy(true);
    setError("");
    try { setLatest((await api.get<JournalItem>(url, { timeout: 12000 })).data); }
    catch (err) { setError(localError(err, t)); }
    finally { setBusy(false); }
  }

  async function change(action: Change) {
    if (busy || conflict) return;
    const values = tags.trim() ? tags.split(/[,，、]/u).map(part => part.normalize("NFKC").trim()) : [];
    if (action === "saved") {
      if (!notes.trim() || Array.from(notes.trim()).length > 2000) return setError(w("noteError"));
      if (!emotion || !rating) return setError(w("invalid"));
      if (values.length > 5 || new Set(values).size !== values.length || !values.every(validJournalTag)) {
        return setError(w("tagError"));
      }
    }
    setBusy(true);
    setError("");
    const token = useAuth.getState().token;
    try {
      if (action === "saved") {
        await api.put(url, { notes: notes.trim(), tags: values, rating: Number(rating), emotion, version }, { timeout: 12000 });
      } else {
        await api.delete(url, { params: { version }, timeout: 12000 });
      }
      if (token !== useAuth.getState().token) return;
      void cache.invalidateQueries({ queryKey: ["exchange", "portfolio", "journal", owner] });
      close(action);
    } catch (err) {
      setRemoving(false);
      const status = isAxiosError(err) ? err.response?.status : undefined;
      if (status === 409) setConflict(true);
      else setError(status === 422 ? w("invalid") : status === 404 ? w("missing") : localError(err, t));
    } finally { setBusy(false); }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!removing) void change("saved");
  }
  return <Dialog title={w(version ? "edit" : "write")} busy={busy} close={close}>
    <form className="money-form journal-form" autoComplete="off" onSubmit={submit}>
      <div className="journal-reference">
        <strong>{initial.symbol} · {t(...productLabel[initial.product])} · {t(...sideLabel[initial.side])}</strong>
        <p>{utc(initial.created_at, true)} UTC · {t(...statusLabel[initial.status])}</p>
        <p>{t("已实现净损益", "Net realized P&L")} {net(initial.realized_pnl)} USDT</p>
        <small>{t("订单编号", "Order ID")} {initial.order_id}</small>
      </div>
      <div className="journal-choices">
        <label>{w("emotion")}
          <select required value={emotion} onChange={e => setEmotion(e.target.value)}>
            <option value="" disabled>{w("select")}</option>
            {emotions.map(mood => <option value={mood} key={mood}>{w(mood)}</option>)}
          </select>
        </label>
        <label>{w("rating")}
          <select required value={rating} onChange={e => setRating(e.target.value)}>
            <option value="" disabled>{w("select")}</option>
            {[1, 2, 3, 4, 5].map(score => <option value={score} key={score}>{score} / 5</option>)}
          </select>
        </label>
      </div>
      <p>{w("ratingHelp")}</p>
      <label>{w("notes")}
        <textarea required rows={4} spellCheck={false} value={notes} placeholder={w("notesHint")}
          onChange={e => setNotes(e.target.value)} />
      </label>
      <label>{w("tags")}
        <input value={tags} spellCheck={false} onChange={e => setTags(e.target.value)} />
      </label>
      <p>{w("tagsHint")}</p>
      {error && <p role="alert" className="down">{error}</p>}
      {conflict ? <>
        <p role="alert" className="journal-conflict">{w("conflict")}</p>
        {latest ? <>
          {latest.version ? <div className="journal-compare">
            <b>{w("latest")} · {latest.emotion && w(latest.emotion)} · {latest.rating} / 5</b>
            <p>{latest.notes}</p><small>{latest.tags.join(" · ")}</small>
          </div> : <p>{w("noLatest")}</p>}
          <button type="button" className="outline" onClick={() => {
            setVersion(latest.version);
            setConflict(false);
            setLatest(undefined);
          }}>{w("resume")}</button>
        </> : <button type="button" className="outline" disabled={busy} onClick={() => void compare()}>{w("check")}</button>}
      </> : removing ? <>
        <p>{w("removeHint")}</p>
        <button type="button" className="outline down" disabled={busy} onClick={() => void change("deleted")}>{w("confirm")}</button>
        <button type="button" className="text-action" disabled={busy} onClick={() => setRemoving(false)}>{w("cancel")}</button>
      </> : <>
        <button className="primary" disabled={busy}>{w("save")}</button>
        {version && <button type="button" className="down" disabled={busy} onClick={() => setRemoving(true)}>{w("remove")}</button>}
      </>}
    </form>
  </Dialog>;
}
