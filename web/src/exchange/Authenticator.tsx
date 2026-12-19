import { useState, type FormEvent } from "react";
import { QRCodeSVG } from "qrcode.react";
import { IconShieldLock } from "@tabler/icons-react";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { localError, useT } from "./language";
import { CurrentPassword } from "./PasswordForm";

type Action = "start" | "backups" | "disable";
type Setup = { secret: string; uri: string };
const titles: Record<Action, [string, string]> = {
  start: ["绑定验证器", "Set up authenticator"],
  backups: ["更换备用码", "Replace backup codes"],
  disable: ["停用验证器", "Disable authenticator"],
};

function AuthenticatorDialog({ email, action, close, refresh }: {
  email: string; action: Action; close: () => void; refresh: () => void;
}) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [setup, setSetup] = useState<Setup>();
  const [codes, setCodes] = useState<string[]>();
  const step = setup ? "enable" : action;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const payload = {
      current_password: data.get("current_password") ?? undefined,
      code: data.get("code")?.toString().trim(),
    };
    form.reset();
    setBusy(true);
    setError("");
    const path = "/exchange/security/authenticator/" + step;
    const config = { timeout: 12000 };
    try {
      // Keep seeds and single-use codes out of query caches and browser storage.
      if (step === "start") {
        setSetup((await api.post<Setup>(path, payload, config)).data);
      } else {
        const response = await api.post<{ codes: string[] }>(path, payload, config);
        setSetup(undefined);
        if (step === "disable") close();
        else setCodes(response.data.codes);
        refresh();
      }
    } catch (err) {
      setError(localError(err, t));
      refresh();
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={codes ? t("一次性备用码", "Single-use backup codes") : t(...titles[action])}
    close={close} busy={busy || !!codes}>
    {codes ? <div className="money-form credential-form">
      <p>{t("请将备用码保存到密码管理器。每个码只能使用一次，关闭后无法再次查看。",
        "Save these codes in a password manager. Each works once and cannot be viewed again after closing.")}</p>
      <pre className="backup-list" dir="ltr" tabIndex={0}>{codes.join("\n")}</pre>
      <p>{t("动态验证码每 30 秒更新一次。刚用过的验证码请等待更新后再登录。",
        "Codes change every 30 seconds. After using one, wait for a new code before signing in.")}</p>
      <button className="primary" onClick={close}>{t("我已保存", "I saved the code")}</button>
    </div> : <form key={step} className="money-form credential-form" onSubmit={submit}>
      {setup ? <>
        <p>{t("请在 5 分钟内用验证器应用扫码，或手动输入下方密钥。请勿分享二维码或密钥。",
          "Scan within 5 minutes or enter the key in your authenticator app. Never share the QR code or key.")}</p>
        <QRCodeSVG value={setup.uri} size={192} marginSize={4} className="authenticator-qr"
          title={t("验证器二维码", "Authenticator QR code")} />
        <code className="recovery-code setup-key" dir="ltr">{setup.secret}</code>
        <label>{t("六位动态验证码", "Six-digit authenticator code")}
          <input type="text" name="code" inputMode="numeric" autoComplete="one-time-code" required
            pattern="[0-9]{6}" minLength={6} maxLength={6} autoFocus />
        </label>
      </> : <>
        {action === "start" && <p>{t("使用 Google Authenticator 等验证器。启用后，登录还需提供动态验证码或备用码。",
          "Use an app such as Google Authenticator. Sign-in will also require an authenticator or backup code.")}</p>}
        {action === "backups" && <p>{t("更换后，原有备用码全部失效。",
          "Replacing backup codes invalidates all previous codes.")}</p>}
        {action === "disable" && <p>{t("停用后，备用码全部失效，仅凭密码即可登录。",
          "Disabling your authenticator removes all backup codes and restores password-only sign-in.")}</p>}
        <p>{t("确认变更后，其他登录会话和所有 API 令牌都会失效。",
          "Confirming the change revokes other sessions and all API tokens.")}</p>
        <CurrentPassword email={email} />
        {action !== "start" && <label>{t("动态验证码或备用码", "Authenticator or backup code")}
          <input type="password" name="code" autoComplete="one-time-code" maxLength={64} required />
        </label>}
      </>}
      {error && <div role="alert" className="down">{error}</div>}
      <button className="primary" disabled={busy}>
        {busy ? t("处理中…", "Working…") : step === "start" ? t("获取二维码", "Get QR code")
          : step === "enable" ? t("确认绑定", "Confirm setup")
          : step === "disable" ? t("确认停用", "Confirm disable") : t("确认更换", "Confirm replacement")}
      </button>
    </form>}
  </Dialog>;
}

export function AuthenticatorPanel({ email, enabled, count, refresh }: {
  email: string; enabled: boolean; count: number; refresh: () => void;
}) {
  const t = useT();
  const [action, setAction] = useState<Action>();
  return <section className="panel authenticator-panel">
    <div>
      <h2><IconShieldLock />{t("验证器双重验证", "Two-factor authentication")}</h2>
      {enabled ? <p>{t("已启用 · 剩余备用码", "Enabled · Backup codes left")} <strong>{count}</strong></p>
        : <p>{t("绑定验证器应用，登录时验证动态码。", "Add a time-based code to your sign-in.")}</p>}
      {enabled && count <= 2 && <p className="down">
        {t("备用码即将用完，请及时更换。", "You are running low on backup codes. Replace them soon.")}
      </p>}
    </div>
    <div className="authenticator-actions">
      {(enabled ? ["backups", "disable"] as const : ["start"] as const).map(item =>
        <button className="outline" key={item} onClick={() => setAction(item)}>{t(...titles[item])}</button>)}
    </div>
    {action && <AuthenticatorDialog action={action} email={email} close={() => setAction(undefined)} refresh={refresh} />}
  </section>;
}
