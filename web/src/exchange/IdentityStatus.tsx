import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { localError, useT } from "./language";
import { identityText, type IdentityReason, type IdentityStatus as Status } from "./locales/identityReview";
import { Loading } from "./ui";

export type IdentityReview = {
  status: Status;
  revision: number;
  submitted_at?: number;
  reviewed_at?: number | null;
  reason?: IdentityReason | null;
  materials_available?: boolean;
  intake_available?: boolean;
};

const originalLimit = 12 * 1024 * 1024;
const sentLimit = 650 * 1024;

async function preparePhoto(file: File) {
  if (!["image/jpeg", "image/png"].includes(file.type) || file.size > originalLimit) throw new Error("photo");
  const bitmap = await createImageBitmap(file);
  const canvas = document.createElement("canvas");
  try {
    const scale = Math.min(1, 1800 / Math.max(bitmap.width, bitmap.height));
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) throw new Error("photo");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.88, 0.75, 0.60]) {
      const jpeg = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
      if (jpeg && jpeg.size <= sentLimit) {
        return await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onerror = reject;
          reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
          reader.readAsDataURL(jpeg);
        });
      }
    }
    throw new Error("photo");
  } finally {
    bitmap.close();
    canvas.width = canvas.height = 0;
  }
}

function Intake({ review, portuguese, onSave }: { review: IdentityReview; portuguese: boolean; onSave: (value: IdentityReview) => void }) {
  const t = useT(), w = identityText(t, portuguese);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const token = useAuth.getState().token;
    const fields = new FormData(event.currentTarget);
    const frontFile = fields.get("front"), backFile = fields.get("back");
    if (!(frontFile instanceof File) || !frontFile.size) return setError(w("photoError"));
    setBusy(true);
    setError("");
    try {
      let front: string, back: string | null;
      try {
        front = await preparePhoto(frontFile);
        back = backFile instanceof File && backFile.size ? await preparePhoto(backFile) : null;
      } catch {
        setError(w("photoError"));
        return;
      }
      if (!token || useAuth.getState().token !== token) return;
      const { data } = await api.post<IdentityReview>("/exchange/identity-review", {
        cpf: String(fields.get("cpf")).trim(), front, back, revision: review.revision,
      }, { timeout: 20000 });
      onSave(data);
    } catch (err) {
      const code = (err as { response?: { data?: { error?: { code?: string } } } }).response?.data?.error?.code;
      setError(code === "invalid_cpf" ? w("invalidCpf") :
        code === "invalid_identity_photo" ? w("photoError") : localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <form className="identity-upload" onSubmit={submit} aria-busy={busy}>
    <fieldset disabled={busy}>
      <label>CPF
        <input name="cpf" inputMode="numeric" maxLength={14} autoComplete="off" spellCheck={false}
          placeholder="000.000.000-00" required />
      </label>
      <label>{w("front")}<input name="front" type="file" accept="image/jpeg,image/png" required /></label>
      <label>{w("back")}<input name="back" type="file" accept="image/jpeg,image/png" /></label>
    </fieldset>
    <p>{w("photoHint")}</p>
    <p>{w("retention")}</p>
    <button className="primary" disabled={busy}>{w(review.status === "not_requested" ? "submit" : "resubmit")}</button>
    {error && <p className="down" role="alert">{error}</p>}
  </form>;
}

export function IdentityStatus({ owner, portuguese, canSubmit }: { owner: string; portuguese: boolean; canSubmit: boolean }) {
  const t = useT(), w = identityText(t, portuguese);
  const cache = useQueryClient();
  const queryKey = ["exchange", "identity-review", owner];
  const review = useQuery({
    queryKey,
    queryFn: async ({ signal }) => (await api.get<IdentityReview>("/exchange/identity-review", { signal })).data,
    retry: false,
  });
  if (!review.data) return <Loading retry={review.isError ? review.refetch : undefined} />;
  const { status, reason, materials_available, intake_available } = review.data;
  const expired = status === "pending" && !materials_available;
  const needsSubmission = canSubmit && (status === "not_requested" || status === "needs_documents" || expired);
  return <div className="identity-status">
    <div role="status">
      <strong>{w(status)}</strong>
      {reason && <p>{w(reason)}</p>}
    </div>
    <p>{w("manualOnly")}</p>
    {expired && <p>{w("expired")}</p>}
    {status === "needs_documents" && <p>{w("resubmitHint")}</p>}
    {needsSubmission && (intake_available ?
      <Intake key={review.data.revision} review={review.data} portuguese={portuguese}
        onSave={value => { cache.setQueryData<IdentityReview>(queryKey, value); }} /> : <p>{w("intakeUnavailable")}</p>)}
  </div>;
}
