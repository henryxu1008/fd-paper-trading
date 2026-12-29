import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { localError, useT } from "./language";
import { trialText } from "./locales/trial";
import { TrialCode } from "./TrialCode";
import "./security.css";

export function CurrentPassword({ email, admin = false }: { email: string; admin?: boolean }) {
  const t = useT();
  return <>
    <input type="hidden" name="username" autoComplete="username" value={email} />
    <label>{admin ? t("管理员密码", "Administrator password") : t("当前密码", "Current password")}
      <input name="current_password" type="password" autoComplete="current-password" required maxLength={256} />
    </label>
  </>;
}

type Props = { recover: true; email?: string; method?: "sent" | "code" | "saved"; back?: (email: string) => void }
  | { recover?: false; email: string; close: () => void };

export function PasswordForm(props: Props) {
  const t = useT();
  const navigate = useNavigate();
  const cache = useQueryClient();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const w = trialText(t);
  const byEmail = props.recover && (props.method === "sent" || props.method === "code");
  const address = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current) return;
    const fields = new FormData(event.currentTarget);
    const input = props.recover ? String(fields.get("email")).trim() : props.email;
    const email = props.recover && props.method ? input.toLowerCase() : input;
    const password = String(fields.get("new_password"));
    const length = Array.from(password).length;
    if (length < 12 || length > 128) return setError(t("新密码须为 12 至 128 个字符。", "Use 12 to 128 characters for your new password."));
    if (password !== fields.get("confirm_password")) return setError(t("两次输入的新密码不一致。", "The new passwords do not match."));
    const identity = props.recover
      ? { email, code: String(fields.get("code")).trim() }
      : { current_password: fields.get("current_password") };
    const token = useAuth.getState().token;
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setBusy(true);
    try {
      // Never retain passwords or recovery codes in the query or mutation cache.
      const endpoint = byEmail ? "/auth/trial/reset" : props.recover ? "/exchange/security/recover" : "/exchange/security/password";
      await api.post(endpoint, { ...identity, new_password: password }, { timeout: 12000, signal: controller.signal });
      if (controller.signal.aborted || token !== useAuth.getState().token) return;
      useAuth.getState().logout();
      cache.removeQueries({ queryKey: ["exchange", "portfolio"] });
      // Protected handles the signed-in branch and keeps the return path.
      if (props.recover) navigate("/login", { replace: true, state: props.method ? { email, reset: true } : { email } });
    } catch (err) {
      if (!controller.signal.aborted) setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  const form = <form className={props.recover ? "panel auth-form" : "money-form credential-form"} onSubmit={submit}>
    {props.recover ? <>
      <h1>{t("找回密码", "Recover account")}</h1>
      {props.method === "sent" && <p role="status" className="up">{w("sent")}</p>}
      <p>{byEmail ? w("resetHint") : t("使用在安全中心保存的一次性恢复码。重置后，恢复码、所有登录会话和 API 令牌都会失效。",
        "Use your saved recovery code. Resetting your password invalidates this code, all sessions and API tokens.")}</p>
      <p>{t("已启用的验证器仍然有效。备用码不能用于重置密码。",
        "Your authenticator stays enabled. Backup codes cannot reset your password.")}</p>
      <label>{t("邮箱", "Email")}
        <input ref={address} type="email" name="email" required maxLength={320} autoComplete="username"
          defaultValue={props.email} disabled={busy} readOnly={props.method === "sent"} />
      </label>
      {byEmail ? <TrialCode disabled={busy} /> : <label>{t("恢复码", "Recovery code")}
        <input name="code" type="password" autoComplete="one-time-code" maxLength={256} required />
      </label>}
    </> : <>
      <p>{t("修改后，恢复码、所有登录会话和 API 令牌都会失效。",
        "Changing your password invalidates your recovery code, all sessions and API tokens.")}</p>
      <CurrentPassword email={props.email} />
    </>}
    <label>{t("新密码", "New password")}
      <input type="password" name="new_password" autoComplete="new-password" required maxLength={256}
        placeholder={t("12 至 128 个字符", "12 to 128 characters")} />
    </label>
    <label>{t("确认新密码", "Confirm new password")}
      <input type="password" name="confirm_password" autoComplete="new-password" required maxLength={256} />
    </label>
    {error && <div className="down" role="alert">{error}</div>}
    <button className="primary" disabled={busy}>
      {busy ? t("处理中…", "Working…") : props.recover ? t("重置密码", "Reset password") : t("确认修改", "Change password")}
    </button>
    {props.recover && props.back && <button className="text-action" type="button" disabled={busy}
      onClick={() => props.back?.(address.current?.value ?? "")}>{w(byEmail ? "newCode" : "byEmail")}</button>}
    {props.recover && <div className="switch-auth"><Link to="/login">{t("返回登录", "Back to login")}</Link></div>}
  </form>;
  return props.recover ? form
    : <Dialog title={t("修改密码", "Change password")} busy={busy} close={props.close}>{form}</Dialog>;
}
