import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate } from "react-router-dom";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import type { IdentityReview } from "./IdentityStatus";
import { localError, useT } from "./language";
import { decisions, identityText, type DocumentType, type IdentityDecision, type IdentityReason } from "./locales/identityReview";
import { pages } from "./routes";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";

type Review = IdentityReview & { user_id: string; email: string; reviewer: string | null };
type Filter = "" | "pending" | IdentityDecision;
const filters: Filter[] = ["pending", "needs_documents", "approved", "rejected", ""];
const actions = Object.keys(decisions) as IdentityDecision[];
const queueKey = ["exchange", "admin", "identity-reviews"];

type Materials = {
  cpf?: string;
  legal_name?: string;
  document_type?: DocumentType;
  document_number?: string;
  front: string;
  back: string | null;
  selfie?: string | null;
};
type ReviewCommand = { decision: IdentityDecision; reason: IdentityReason; revision: number; request_id: string };

function ReviewDialog({ review, close, saved }: { review: Review; close: () => void; saved: () => void }) {
  const t = useT(), w = identityText(t);
  const [decision, choose] = useState<IdentityDecision>();
  const [reason, setReason] = useState<IdentityReason>();
  const [materials, setMaterials] = useState<Materials>();
  const [loading, setLoading] = useState(!!review.materials_available);
  const [materialError, setMaterialError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState<ReviewCommand>();
  const endpoint = "/exchange/admin/identity-reviews/" + encodeURIComponent(review.user_id);

  useEffect(() => {
    if (!review.materials_available) return;
    const controller = new AbortController();
    api.get<Materials>(endpoint + "/materials", {
      signal: controller.signal, params: { revision: review.revision }, timeout: 12000,
    }).then(({ data }) => {
      if (!controller.signal.aborted) setMaterials(data);
    }).catch(err => {
      if (!controller.signal.aborted) setMaterialError(localError(err, t));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [endpoint, review.materials_available, review.revision, t]);

  const choice = decision ? decisions[decision] : undefined;
  const valid = !!reason && choice?.reasons.some(value => value === reason);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !decision || !reason || !valid || (decision === "approved" && !materials)) return;
    const command = retry ?? { decision, reason, revision: review.revision, request_id: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      await api.post(endpoint, command, { timeout: 12000 });
      saved();
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (!status || status >= 500 || status === 408) {
        setRetry(command);
        setError(t("结果尚未确认，可重试同一决定。", "The result is unconfirmed. You can retry the same decision."));
      } else setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={w("console")} close={close} busy={busy}>
    <form className="money-form" onSubmit={submit} aria-busy={busy}>
      <strong>{review.email}</strong>
      {loading ? <Loading /> : materials ? <section className="identity-materials">
        {materials.cpf && <div><strong>CPF</strong> <span>{materials.cpf}</span></div>}
        {materials.legal_name && <div><strong>{w("legalName")}</strong> <span>{materials.legal_name}</span></div>}
        {materials.document_type && <div><strong>{w("documentType")}</strong> <span>{w(materials.document_type)}</span></div>}
        {materials.document_number && <div><strong>{w("documentNumber")}</strong> <span>{materials.document_number}</span></div>}
        <div className="identity-photo-grid">
          <figure><figcaption>{w("front")}</figcaption><img alt={w("front")} src={"data:image/jpeg;base64," + materials.front} /></figure>
          {materials.back && <figure><figcaption>{w("back")}</figcaption><img alt={w("back")} src={"data:image/jpeg;base64," + materials.back} /></figure>}
          {materials.selfie && <figure><figcaption>{w("selfie")}</figcaption><img alt={w("selfie")} src={"data:image/jpeg;base64," + materials.selfie} /></figure>}
        </div>
      </section> : <p role="status">{materialError || w("expired")}</p>}
      <fieldset className="money-form" disabled={busy || !!retry}>
        <label>{t("审核决定", "Decision")}
          <select required value={decision ?? ""} onChange={event => {
            choose(event.target.value as IdentityDecision || undefined);
            setReason(undefined);
          }}>
            <option value="">{t("请选择操作", "Choose an action")}</option>
            {actions.map(value => <option key={value} value={value} disabled={value === "approved" && !materials}>
              {w(decisions[value].action)}
            </option>)}
          </select>
        </label>
        {choice && <label>{t("操作原因", "Reason")}
          <select required value={reason ?? ""} onChange={event => setReason(event.target.value as IdentityReason || undefined)}>
            <option value="">{t("请选择原因", "Choose a reason")}</option>
            {choice.reasons.map(value => <option key={value} value={value}>{w(value)}</option>)}
          </select>
        </label>}
      </fieldset>
      <p>{w("retention")}</p>
      {error && <p className="down" role="alert">{error}</p>}
      <button className="primary" disabled={busy || !valid || (decision === "approved" && !materials)}>
        {t("确认操作", "Confirm action")}
      </button>
    </form>
  </Dialog>;
}

function Queue({ owner }: { owner: string }) {
  const t = useT(), w = identityText(t);
  const cache = useQueryClient();
  const [status, setStatus] = useState<Filter>("pending");
  const [term, setTerm] = useState("");
  const [q, setQuery] = useState("");
  const [offsets, setOffsets] = useState<number[]>([0]);
  const [selected, select] = useState<Review>();
  const [saved, setSaved] = useState(false);
  const offset = offsets.at(-1) ?? 0;
  const queue = useQuery({
    queryKey: [...queueKey, owner, status, q, offset],
    queryFn: async ({ signal }) => (await api.get<{ items: Review[]; next: number | null }>("/exchange/admin/identity-reviews", {
      signal, params: { status: status || undefined, q, offset },
    })).data,
    retry: false,
  });

  function refresh() {
    void cache.invalidateQueries({ queryKey: queueKey });
  }

  return <div className="wallet operator-console">
    <div className="page-top">
      <h1>{w("console")}</h1>
      <Link className="outline" to={pages.admin}>{t("返回管理后台", "Back to administration")}</Link>
    </div>
    <p>{w("manualOnly")}</p>
    <section className="panel activity">
      <div className="category-tabs">
        {filters.map(value => <button key={value} aria-pressed={status === value} onClick={() => {
          setStatus(value);
          setOffsets([0]);
          setSaved(false);
        }}>{value ? w(value) : t("全部", "All")}</button>)}
      </div>
      <div className="page-top operator-tools">
        <form onSubmit={event => {
          event.preventDefault();
          setQuery(term.trim());
          setOffsets([0]);
          setSaved(false);
        }}>
          <input type="search" value={term} maxLength={320} onChange={event => setTerm(event.target.value)}
            aria-label={t("按邮箱搜索", "Search by email")} placeholder={t("按邮箱搜索", "Search by email")} />
          <button className="outline">{t("搜索", "Search")}</button>
        </form>
        <button className="outline" onClick={refresh} disabled={queue.isFetching}>{t("刷新", "Refresh")}</button>
      </div>
      {saved && <p className="up" role="status">{t("审核决定已保存。", "Review decision saved.")}</p>}
      {queue.isError || !queue.data ? <Loading retry={queue.isError ? queue.refetch : undefined} /> :
        <Table columns={[t("账户邮箱", "Account email"), t("提交时间", "Submitted"), t("审核状态", "Review status"),
          t("审核结果", "Decision details"), t("操作", "Actions")]} rows={queue.data.items.map(review => ({ key: review.user_id, cells: [
          review.email,
          review.submitted_at ? utc(review.submitted_at, true) + " UTC" : "—",
          w(review.status),
          review.reason && review.reviewer && review.reviewed_at ? <div>
            <div>{w(review.reason)}</div>
            <small>{review.reviewer} · {utc(review.reviewed_at, true)} UTC</small>
          </div> : "—",
          review.status === "pending" ? <button className="outline" onClick={() => {
              select(review);
              setSaved(false);
            }}>{w("open")}</button> : "—",
        ] }))} />}
      <div className="ledger-nav">
        <button className="outline" disabled={offsets.length < 2} onClick={() => setOffsets(offsets.slice(0, -1))}>
          {t("上一页", "Previous")}
        </button>
        <button className="outline" disabled={queue.data?.next == null} onClick={() => {
          if (queue.data?.next != null) setOffsets([...offsets, queue.data.next]);
        }}>{t("下一页", "Next")}</button>
      </div>
    </section>
    {selected && <ReviewDialog key={selected.user_id + ":" + selected.revision} review={selected}
      close={() => { select(undefined); refresh(); }} saved={() => {
        select(undefined);
        setSaved(true);
        refresh();
      }} />}
  </div>;
}

export default function AdminIdentityReviews() {
  return <Protected>{({ user }) => user.is_admin ? <Queue owner={user.id} /> :
    <Navigate to={pages.account} replace />}</Protected>;
}
