import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { IconDevices, IconHistory, IconKey, IconLock, IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import { localError, useT } from "./language";
import { CurrentPassword, PasswordForm } from "./PasswordForm";
import { Protected, Table } from "./Wallet";
import { Loading } from "./ui";
import { AuthenticatorPanel } from "./Authenticator";
import { useTrial } from "./TrialProvider";
import { trialLabel, trialText } from "./locales/trial";
import { PrivacyPanel, privacyKey } from "./Privacy";
import { privacyLabel } from "./locales/privacy";

type Session = {
  id: string; device: string; current: boolean; created_at: number; last_seen: number; expires_at: number;
};
type SecurityInfo = {
  sessions: Session[];
  recovery_enabled: boolean;
  email_verified?: boolean;
  email_delivery?: boolean;
  authenticator_enabled: boolean;
  backup_count: number;
  events: { action: string; device: string; time: number }[];
};
const labels: Record<string, [string, string]> = {
  trial_verified: trialLabel("verified"),
  trial_manual_join: trialLabel("manualJoin"),
  trial_public_join: trialLabel("publicJoin"),
  privacy_export: privacyLabel("exported"),
  account_closed: privacyLabel("closed"),
  login: ["登录", "Log in"], logout: ["退出登录", "Log out"],
  password_changed: ["已修改密码", "Password changed"], password_recovered: ["已重置密码", "Password reset"],
  recovery_created: ["已生成恢复码", "Recovery code generated"], session_revoked: ["已退出设备", "Session revoked"],
  others_revoked: ["已退出其他设备", "Other sessions revoked"],
  authenticator_enabled: ["已启用验证器", "Authenticator enabled"],
  authenticator_disabled: ["已停用验证器", "Authenticator disabled"],
  backups_replaced: ["已更换备用码", "Backup codes replaced"],
  backup_used: ["已使用备用码", "Backup code used"],
  developer_create: ["已创建开发密钥", "Developer key created"],
  developer_revoke: ["已撤销开发密钥", "Developer key revoked"],
  webhook_create: ["已启用 Webhook", "Webhook enabled"],
  webhook_revoke: ["已停用 Webhook", "Webhook disabled"],
  discipline_update: ["已修改交易限额", "Trading limits changed"],
  discipline_cooldown: ["已开启冷静期", "Cooling-off period started"],
};

type Operation = { type: "recovery"; renew: boolean } | { type: "revoke"; session?: Session };

function SecurityDialog({ op, email, close, refresh }: {
  op: Operation; email: string; close: () => void; refresh: () => void;
}) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [code, setCode] = useState("");
  const title = op.type === "recovery" ? t("恢复码", "Recovery code")
    : op.session ? t("退出此设备", "Sign out session") : t("退出其他设备", "Sign out other sessions");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    const config = { timeout: 12000 };
    try {
      if (op.type === "recovery") {
        const current_password = new FormData(event.currentTarget).get("current_password");
        const result = await api.post<{ code: string }>("/exchange/security/recovery", { current_password }, config);
        setCode(result.data.code);
      } else {
        if (op.session) await api.delete("/exchange/security/sessions/" + encodeURIComponent(op.session.id), config);
        else await api.post("/exchange/security/revoke-others", {}, config);
        close();
      }
      refresh();
    } catch (err) {
      setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }
  return <Dialog title={title} close={close} busy={busy || !!code}>
    {code ? <div className="money-form">
      <p>{t("恢复码仅显示一次，请保存到密码管理器。切勿与他人分享。",
        "This code is shown only once. Save it in your password manager and never share it.")}</p>
      <code className="recovery-code" dir="ltr">{code}</code>
      <button className="primary" onClick={close}>{t("我已保存", "I saved the code")}</button>
    </div> : <form className="money-form credential-form" onSubmit={submit}>
      {op.type === "recovery" ? <>
        <p>{op.renew
          ? t("重新生成后，原恢复码立即失效。", "Generating a new code immediately invalidates your previous code.")
          : t("忘记密码时，用邮箱和恢复码重置密码。每个恢复码只能使用一次。",
            "Reset a forgotten password with your email and recovery code. Each code works once.")}</p>
        <CurrentPassword email={email} />
      </> : op.session ? <div>
        <strong>{op.session.device}</strong>
        <p>{t("上次活动", "Last active")} · {utc(op.session.last_seen, true)} UTC</p>
      </div> : <p>{t("仅保留当前登录会话，其他设备需重新登录。", "Keep this session and sign out all other sessions.")}</p>}
      {error && <div role="alert" className="down">{error}</div>}
      <button className="primary" disabled={busy}>{busy ? t("处理中…", "Working…")
        : op.type === "recovery" ? t("确认生成", "Generate code") : t("确认退出", "Confirm sign out")}</button>
    </form>}
  </Dialog>;
}

function SecurityCenter({ id, email }: { id: string; email: string }) {
  const t = useT();
  const trial = useTrial();
  const cache = useQueryClient();
  const [operation, setOperation] = useState<Operation | "password">();
  const info = useQuery({
    queryKey: ["exchange", "portfolio", "security", id],
    queryFn: async ({ signal }) => (await api.get<SecurityInfo>("/exchange/security", { signal, timeout: 10000 })).data,
    gcTime: 0, retry: false,
  });
  const refresh = () => {
    void info.refetch();
    if (trial) void cache.invalidateQueries({ queryKey: privacyKey(id) });
  };
  const close = () => setOperation(undefined);
  if (!info.data) return <Loading retry={info.isError ? refresh : undefined} />;
  const { sessions, recovery_enabled, events } = info.data;
  return <div className="wallet security-center">
    <div className="page-top">
      <h1>{t("安全中心", "Account security")}</h1>
      <button className="outline" onClick={refresh} disabled={info.isFetching}>
        <IconRefresh size={16} />{t("刷新", "Refresh")}
      </button>
    </div>
    {info.isError && <div className="down" role="alert">{localError(info.error, t)}</div>}
    <div className="credential-settings">
      <section className="panel">
        <h2><IconLock />{t("登录密码", "Login password")}</h2>
        <p>{email}</p>
        {trial && info.data.email_verified === false && <p>{trialText(t)("unverified")}</p>}
        <button className="outline" onClick={() => setOperation("password")}>{t("修改密码", "Change password")}</button>
      </section>
      <section className="panel">
        <h2><IconKey />{t("恢复码", "Recovery code")}</h2>
        <p>{recovery_enabled ? t("已启用 · 忘记密码时可用", "Enabled · Recover a forgotten password")
          : trial ? trialText(t)(info.data.email_verified && info.data.email_delivery ? "optional" : "saveRecovery")
          : t("尚未设置，忘记密码后将无法自助重置。", "Set up a code to reset a forgotten password.")}</p>
        <button className={recovery_enabled ? "outline" : "primary"}
          onClick={() => setOperation({ type: "recovery", renew: recovery_enabled })}>
          {recovery_enabled ? t("重新生成恢复码", "Replace recovery code") : t("生成恢复码", "Generate recovery code")}
        </button>
      </section>
    </div>
    <AuthenticatorPanel email={email} enabled={info.data.authenticator_enabled}
      count={info.data.backup_count} refresh={refresh} />
    {trial && <PrivacyPanel id={id} email={email} onExport={() => void info.refetch()} />}
    <section className="panel">
      <div className="page-top">
        <h2><IconDevices />{t("登录设备", "Active sessions")} · {sessions.length}</h2>
        <button className="outline" disabled={!sessions.some(session => !session.current)}
          onClick={() => setOperation({ type: "revoke" })}>{t("退出其他设备", "Sign out other sessions")}</button>
      </div>
      <Table columns={[t("设备", "Device"), t("登录时间", "Signed in") + " (UTC)", t("上次活动", "Last active") + " (UTC)",
        t("到期时间", "Expires") + " (UTC)", t("操作", "Action")]}
        rows={sessions.map(session => ({ key: session.id, cells: [session.device, utc(session.created_at, true),
          utc(session.last_seen, true), utc(session.expires_at, true),
          session.current ? <span className="up">{t("当前设备", "This session")}</span>
            : <button className="text-action" onClick={() => setOperation({ type: "revoke", session })}>
              {t("退出此设备", "Sign out session")}</button>] }))} />
    </section>
    <section className="panel">
      <h2><IconHistory />{t("近期安全记录", "Recent security activity")}</h2>
      <Table columns={[t("事件", "Event"), t("设备", "Device"), t("时间", "Time") + " (UTC)"]}
        rows={events.map((event, i) => ({ key: i, cells: [labels[event.action] ? t(...labels[event.action]) : event.action,
          event.device, utc(event.time, true)] }))} />
    </section>
    {operation === "password" ? <PasswordForm email={email} close={close} />
      : operation && <SecurityDialog op={operation} email={email} close={close} refresh={refresh} />}
  </div>;
}

export default function Security() {
  return <Protected>{({ user }) => <SecurityCenter key={user.id} id={user.id} email={user.email} />}</Protected>;
}
