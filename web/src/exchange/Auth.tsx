import { useEffect, useRef, useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { TokenResponse } from "../api/types";
import { useAuth } from "../store/auth";
import { FactorInput, useLoginFactor } from "../components/FactorInput";
import { errorCode, localError, useT } from "./language";
import { afterLogin } from "./routes";
import { ModeRoute, usePublicSignup, useTrial } from "./TrialProvider";
import { trialText } from "./locales/trial";
import { privacyText } from "./locales/privacy";
import { TrialCode } from "./TrialCode";

// Consume the fragment before trial mode resolves. Keep it out of router state,
// query strings, return URLs and storage, including on invalid or local links.
export function Registration() {
  const location = useLocation();
  const navigate = useNavigate();
  // Even a malformed invite link must not silently open an ordinary account.
  const [prefill, setPrefill] = useState<string>();
  const linked = location.hash.startsWith("#invite=");
  useEffect(() => {
    if (!linked) return;
    setPrefill(/^#invite=([a-f0-9]{32})$/i.exec(location.hash)?.[1] ?? "");
    navigate(location.pathname + location.search, { replace: true, state: location.state });
  }, [linked, location, navigate]);
  return linked ? null : <ModeRoute><Auth register prefill={prefill} /></ModeRoute>;
}

export function Auth({ register = false, prefill }: { register?: boolean; prefill?: string }) {
  const t = useT();
  const trial = useTrial();
  const publicSignup = usePublicSignup();
  const [useCode, setUseCode] = useState(prefill !== undefined);
  const withCode = trial && (!publicSignup || useCode);
  const w = trialText(t);
  const location = useLocation();
  const navigate = useNavigate();
  const credentials = useAuth();
  const cache = useQueryClient();
  const [email, setEmail] = useState<string>(location.state?.email ?? "");
  const [invite, setInvite] = useState(() => new URLSearchParams(location.search).get("ref")?.trim().toUpperCase() ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);
  const factor = useLoginFactor();
  const next = afterLogin(location.state?.from, trial);
  if (credentials.token) return <Navigate to={next} replace />;

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (request.current) return;
    if (register && trial && (Array.from(password).length < 12 || Array.from(password).length > 128)) {
      return setError(w("trial_password"));
    }
    const controller = new AbortController();
    request.current = controller;
    const config = { timeout: 12000, signal: controller.signal };
    const body = { email: trial ? email.trim().toLowerCase() : email.trim(), password };
    let created = false;
    setBusy(true);
    setError("");
    try {
      if (register) {
        const invitation = !trial ? { referral_code: invite.trim() || undefined }
          : withCode ? { trial_code: String(new FormData(e.currentTarget).get("code")).trim() } : {};
        await api.post("/auth/register", { ...body, ...invitation }, config);
        if (controller.signal.aborted || useAuth.getState().token) return;
        created = true;
      }
      const { data } = await api.post<TokenResponse>("/auth/login", { ...body, ...factor.fields() }, config);
      if (controller.signal.aborted || useAuth.getState().token) return;
      cache.removeQueries({ queryKey: ["exchange", "portfolio"] });
      credentials.setToken(data.access_token);
      navigate(next, { replace: true });
    } catch (err) {
      if (controller.signal.aborted || useAuth.getState().token) return;
      if (created) {
        // A failed sign-in must not resubmit the completed registration.
        navigate("/login", { replace: true, state: { from: next, email: body.email, registered: true } });
      } else if (register && isAxiosError(err) && (!err.response || err.response.status >= 500 || err.response.status === 408)) {
        setError(t("注册结果暂时无法确认。请先尝试登录，避免重复注册。",
          "Registration is unconfirmed. Try signing in before registering again."));
      } else if (register && publicSignup && errorCode(err) === "trial_invite_conflict") {
        setError(w("reservedEmail"));
      } else if (register || !factor.requested(err)) setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  return <div className="auth-page">
    <form className="panel auth-form" onSubmit={submit}>
      <h1>{register ? trial && !publicSignup ? w("signup") : t("注册账户", "Create account") : t("登录", "Log in")}</h1>
      {trial && <p><strong>{w("mode")}</strong> · {w("scope")}</p>}
      {trial && !register && credentials.closed && /^\/security\/?(?:\?|$)/.test(location.state?.from) &&
        <p role="status" className="up">{privacyText(t)("done")}</p>}
      <p>{register ? trial ? w(withCode ? "activation" : "publicAccount") : t("注册即获 10,000 练习 USDT，无现金价值。", "Receive 10,000 practice USDT with no cash value.")
        : location.state?.registered === true ?
          t("账户已创建，自动登录未完成。请重新输入密码登录。",
            "Account created. Automatic sign-in failed. Enter your password to log in.") :
          trial ? location.state?.reset ? w("resetDone") : null :
            t("使用本机练习账户登录", "Sign in with your local practice account")}</p>
      <label>{t("邮箱", "Email")}
        <input type="email" required disabled={busy} maxLength={320} autoComplete="email" placeholder="name@example.com"
          value={email} onChange={e => { factor.reset(); setEmail(e.target.value); }} />
      </label>
      {register && publicSignup && <button type="button" className="text-action" disabled={busy}
        aria-expanded={useCode} onClick={() => { setUseCode(!useCode); setError(""); }}>
        {w(useCode ? "withoutCode" : "withCode")}
      </button>}
      {register && withCode && <TrialCode invite disabled={busy} prefill={prefill} />}
      {register && !trial && <label>{t("邀请码（选填）", "Invitation code (optional)")}
        <input autoComplete="off" disabled={busy} maxLength={12} value={invite}
          onChange={event => setInvite(event.target.value.toUpperCase().trim())} />
      </label>}
      <label>{t("密码", "Password")}
        <input type="password" required disabled={busy} minLength={register ? trial ? 12 : 8 : 1} maxLength={256}
          autoComplete={register ? "new-password" : "current-password"}
          placeholder={register ? trial ? t("12 至 128 个字符", "12 to 128 characters")
            : t("至少 8 位，请勿复用真实账户密码", "Use at least 8 unique characters") : undefined}
          value={password} onChange={e => setPassword(e.target.value)} />
      </label>
      <FactorInput factor={factor} label={t("动态验证码或备用码", "Authenticator or backup code")} />
      {error && <div role="alert" className="down">{error}</div>}
      <button type="submit" className="primary" disabled={busy}>
        {busy ? t("处理中…", "Working…") : register ? t("注册", "Sign up") : t("登录", "Log in")}
      </button>
      {!register && <Link className="text-action" to="/recover" state={{ email }}>{t("找回密码", "Recover account")}</Link>}
      <div className="switch-auth">{register ? t("已有账户？", "Already registered? ") : t("还没有账户？", "New here? ")}
        <Link to={register ? "/login" : "/register"} state={{ from: next, email }}>
          {register ? t("去登录", "Log in") : trial && !publicSignup ? w("signup") : t("去注册", "Sign up")}
        </Link>
      </div>
    </form>
  </div>;
}
