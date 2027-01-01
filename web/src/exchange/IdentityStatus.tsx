import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { localError, useT } from "./language";
import { documentTypes, identityText, type DocumentType, type IdentityReason, type IdentityStatus as Status } from "./locales/identityReview";
import { pages } from "./routes";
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

const originalLimit = 5 * 1024 * 1024;
const sentLimit = 650 * 1024;
const threePhotoLimit = 425 * 1024;
const photoTypes = ["image/jpeg", "image/png", "image/webp"];

class PhotoError extends Error {
  constructor(readonly label: "photoTooLarge" | "photoFormat") { super(label); }
}

async function preparePhoto(file: File, limit: number) {
  if (file.size > originalLimit) throw new PhotoError("photoTooLarge");
  if (file.type ? !photoTypes.includes(file.type) : !/\.(?:jpe?g|png|webp)$/i.test(file.name)) {
    throw new PhotoError("photoFormat");
  }
  const source = URL.createObjectURL(file);
  const image = new Image();
  const canvas = document.createElement("canvas");
  try {
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = reject;
      image.src = source;
    });
    const scale = Math.min(1, 1800 / Math.max(image.naturalWidth, image.naturalHeight));
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) throw new Error("photo");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.88, 0.75, 0.60]) {
      const jpeg = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
      if (jpeg && jpeg.size <= limit) {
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
    URL.revokeObjectURL(source);
    canvas.width = canvas.height = 0;
  }
}

function Intake({ review, onSave }: { review: IdentityReview; onSave: (value: IdentityReview) => void }) {
  const t = useT(), w = identityText(t);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [documentType, setDocumentType] = useState<DocumentType>("identity_card");
  const passport = documentType === "passport";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const token = useAuth.getState().token;
    const fields = new FormData(event.currentTarget);
    const frontFile = fields.get("front"), backFile = fields.get("back"), selfieFile = fields.get("selfie");
    if (!(frontFile instanceof File) || !frontFile.size) return setError(w("photoError"));
    const hasBack = !passport && backFile instanceof File && backFile.size > 0;
    if (!passport && !hasBack) return setError(w("detailsError"));
    const legalName = String(fields.get("legal_name")).trim();
    const documentNumber = String(fields.get("document_number")).trim();
    if (!legalName || !documentNumber) return setError(w("detailsError"));
    setBusy(true);
    setError("");
    try {
      let front: string, back: string | null, selfie: string | null;
      try {
        const hasSelfie = selfieFile instanceof File && selfieFile.size > 0;
        const photoLimit = hasBack && hasSelfie ? threePhotoLimit : sentLimit;
        front = await preparePhoto(frontFile, photoLimit);
        back = hasBack ? await preparePhoto(backFile, photoLimit) : null;
        selfie = hasSelfie ? await preparePhoto(selfieFile, photoLimit) : null;
      } catch (err) {
        setError(w(err instanceof PhotoError ? err.label : "photoError"));
        return;
      }
      if (!token || useAuth.getState().token !== token) return;
      const { data } = await api.post<IdentityReview>("/exchange/identity-review", {
        legal_name: legalName, document_type: documentType, document_number: documentNumber,
        front, back, selfie, revision: review.revision,
      }, { timeout: 20000 });
      onSave(data);
    } catch (err) {
      const code = (err as { response?: { data?: { error?: { code?: string } } } }).response?.data?.error?.code;
      setError(code === "invalid_identity_upload" ? w("detailsError") :
        code === "invalid_identity_photo" ? w("photoError") : localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <form className="identity-upload" onSubmit={submit} aria-busy={busy}>
    <fieldset disabled={busy}>
      <label>{w("legalName")}<input name="legal_name" autoComplete="name" maxLength={120} required /></label>
      <label>{w("documentType")}
        <select name="document_type" value={documentType} onChange={event => {
          setDocumentType(event.target.value as DocumentType);
          setError("");
        }}>
          {documentTypes.map(type => <option key={type} value={type}>{w(type)}</option>)}
        </select>
      </label>
      <label>{w("documentNumber")}
        <input name="document_number" autoComplete="off" spellCheck={false} maxLength={40} required />
      </label>
      <p>{w("photoHint")}</p>
      <label>{w(passport ? "passportPage" : "front")}<input name="front" type="file" accept={photoTypes.join(",")} required /></label>
      {!passport && <label>{w("back")}<input name="back" type="file" accept={photoTypes.join(",")} required /></label>}
      <label>{w("selfieOptional")}<input name="selfie" type="file" accept={photoTypes.join(",")} /></label>
    </fieldset>
    <p>{w("retention")}</p>
    <button className="primary" disabled={busy}>{w(busy ? "submitting" : review.status === "not_requested" ? "submit" : "resubmit")}</button>
    {error && <p className="down" role="alert">{error}</p>}
  </form>;
}

export function IdentityStatus({ owner, canSubmit }: { owner: string; canSubmit: boolean }) {
  const t = useT(), w = identityText(t);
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
  return <div className="identity-status" data-review={status}>
    <div role="status">
      <span>{w("reviewStatus")}</span> <strong>{w(status)}</strong>
      {reason && <p>{w(reason)}</p>}
    </div>
    <p>{w("manualOnly")}</p>
    {!canSubmit && <>
      <p>{w("adminReviewOnly")}</p>
      <Link className="outline" to={pages.adminIdentity}>{w("console")}</Link>
    </>}
    {canSubmit && status === "approved" && <p>{w("approvedHint")}</p>}
    {canSubmit && status === "pending" && materials_available && <p>{w("pendingHint")}</p>}
    {expired && <p>{w("expired")}</p>}
    {status === "needs_documents" && <p>{w("resubmitHint")}</p>}
    {needsSubmission && (intake_available ?
      <Intake key={review.data.revision} review={review.data}
        onSave={value => { cache.setQueryData<IdentityReview>(queryKey, value); }} /> : <p>{w("intakeUnavailable")}</p>)}
  </div>;
}
