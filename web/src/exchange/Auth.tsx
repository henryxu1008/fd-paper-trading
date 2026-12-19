import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { TokenResponse } from "../api/types";
import { useAuth } from "../store/auth";
import { FactorInput, useLoginFactor } from "../components/FactorInput";
import { localError, useT } from "./language";
import { afterLogin } from "./routes";

export function Auth({ register = false }: { register?: boolean }) {
  const t = useT();
  const location = useLocation();
  const navigate = useNavigate();
  const credentials = useAuth();
  const cache = useQueryClient();
  const [email, setEmail] = useState<string>(location.state?.email ?? "");
  const [invite, setInvite] = useState(() => new URLSearchParams(location.search).get("ref") ?? "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const factor = useLoginFactor();
  const next = afterLogin(location.state?.from);
  if (credentials.token) return <Navigate to={next} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const body = { email: email.trim(), password };
      if (register) await api.post("/auth/register", { ...body, referral_code: invite.trim() || undefined }, { timeout: 12000 });
      const { data } = await api.post<TokenResponse>("/auth/login", { ...body, ...factor.fields() }, { timeout: 12000 });
      cache.removeQueries({ queryKey: ["exchange", "portfolio"] });
      credentials.setToken(data.access_token);
      navigate(next, { replace: true });
    } catch (err) {
      if (register || !factor.requested(err)) setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <div className="auth-page">
    <form className="panel auth-form" onSubmit={submit}>
      <h1>{register ? t("注册账户", "Create account") : t("登录", "Log in")}</h1>
      <p>{register ? t("注册即获 10,000 模拟 USDT，无现金价值。", "Receive 10,000 practice USDT with no cash value.")
        : t("使用本机模拟账户登录", "Sign in with your local practice account")}</p>
      <label>{t("邮箱", "Email")}
        <input type="email" required maxLength={320} autoComplete="email" placeholder="name@example.com"
          value={email} onChange={e => { factor.reset(); setEmail(e.target.value); }} />
      </label>
      {register && <label>{t("邀请码（选填）", "Invitation code (optional)")}
        <input autoComplete="off" maxLength={12} value={invite}
          onChange={event => setInvite(event.target.value.toUpperCase().trim())} />
      </label>}
      <label>{t("密码", "Password")}
        <input type="password" required minLength={register ? 8 : 1} maxLength={256}
          autoComplete={register ? "new-password" : "current-password"}
          placeholder={register ? t("至少 8 位，请勿复用真实账户密码", "Use at least 8 unique characters") : undefined}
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
          {register ? t("去登录", "Log in") : t("去注册", "Sign up")}
        </Link>
      </div>
    </form>
  </div>;
}
