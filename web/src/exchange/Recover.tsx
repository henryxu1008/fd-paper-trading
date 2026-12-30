import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { PasswordForm } from "./PasswordForm";
import { usePublicSignup, useTrial } from "./TrialProvider";
import { localError, useT } from "./language";
import { trialText } from "./locales/trial";

function TrialRecovery({ initialEmail }: { initialEmail?: string }) {
  const t = useT(), w = trialText(t);
  const [email, setEmail] = useState(initialEmail ?? "");
  const publicSignup = usePublicSignup();
  const [step, setStep] = useState<"request" | "sent" | "code" | "saved">(publicSignup ? "saved" : "request");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  async function send(event: FormEvent) {
    event.preventDefault();
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      await api.post("/auth/trial/request-reset", { email: email.trim().toLowerCase() },
        { timeout: 12000, signal: controller.signal });
      if (!controller.signal.aborted && !useAuth.getState().token) setStep("sent");
    } catch (err) {
      if (!controller.signal.aborted) setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  if (step !== "request") return <PasswordForm recover email={email} method={step}
    back={value => { setEmail(value); setError(""); setStep("request"); }} />;
  return <form className="panel auth-form" onSubmit={send}>
    <h1>{t("找回密码", "Recover account")}</h1>
    <p>{w("recoveryHint")}</p>
    <label>{t("邮箱", "Email")}
      <input type="email" required maxLength={320} autoComplete="username" disabled={busy}
        value={email} onChange={event => setEmail(event.target.value)} />
    </label>
    {error && <div className="down" role="alert">{error}</div>}
    <button className="primary" disabled={busy}>{busy ? t("处理中…", "Working…") : w("sendCode")}</button>
    <button className="outline" type="button" disabled={busy} onClick={() => setStep("code")}>{w("haveCode")}</button>
    <button className="text-action" type="button" disabled={busy} onClick={() => setStep("saved")}>{w("byRecovery")}</button>
    <div className="switch-auth"><Link to="/login" state={{ email }}>{t("返回登录", "Back to login")}</Link></div>
  </form>;
}

export default function Recover() {
  const { state } = useLocation();
  const trial = useTrial();
  const signedIn = useAuth(auth => !!auth.token);
  if (signedIn) return <Navigate to="/security" replace />;
  return <div className="auth-page">{trial
    ? <TrialRecovery initialEmail={state?.email} /> : <PasswordForm recover email={state?.email} />}</div>;
}
