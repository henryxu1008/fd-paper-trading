import { useState, type FormEvent, type ReactNode } from "react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { localError, useT } from "./language";
import { CurrentPassword } from "./PasswordForm";
import type { Role } from "./portal";

export const roleLabels: Record<Role, [string, string]> = {
  member: ["普通用户", "Member"], admin: ["管理员", "Admin"], operator: ["运营专员", "Operator"],
  analyst: ["经营分析师", "Business analyst"], auditor: ["审计员", "Auditor"],
  moderator: ["社区审核员", "Moderator"], support: ["客服专员", "Support agent"],
};

export const rights: Record<Role, [string, string]> = {
  member: ["无后台权限", "No console access"],
  admin: ["全部后台权限，仅可通过服务器管理命令授予。", "Full access. Granted only via a server administration command."],
  operator: ["管理活动、公告和运营配置，可查看经营分析。", "Manage events, announcements and settings. View analytics."],
  analyst: ["查看和导出经营分析汇总。", "View and export aggregate analytics."],
  auditor: ["查看和导出审计记录，查看运行监控与指标。", "View and export audit records. Inspect runtime and metrics."],
  moderator: ["查看和处置社区举报。", "Review and resolve community reports."],
  support: ["在客服工作台处理工单。", "Handle tickets at the support desk."],
};

type Props = {
  title: string; email: string; endpoint: string; disabled?: boolean; children: ReactNode;
  close: () => void; success: () => void; prepare: () => Record<string, unknown> | string;
};

// One confirmation path for account changes and publishing. Failed requests
// (including Axios config) must never enter the query client or its log.
export function AdminCommand({ title, email, endpoint, disabled, children, close, success, prepare }: Props) {
  const t = useT();
  const { portfolio } = useExchange();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState<Record<string, unknown>>();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || disabled) return;
    const fields = retry ?? prepare();
    if (typeof fields === "string") return setError(fields);
    const length = Array.from(reason.trim()).length;
    if (length < 3 || length > 200) return setError(t("请填写 3 至 200 个字符的原因。", "Enter a reason of 3 to 200 characters."));
    const password = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement;
    const command = retry ?? { ...fields, request_id: crypto.randomUUID(), reason: reason.trim() };
    const body = { ...command, password: password.value };
    password.value = "";
    setBusy(true);
    setError("");
    try {
      await api.post("/exchange/admin/" + endpoint, body, { timeout: 12000 });
      success();
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (!status || status >= 500 || status === 408) setRetry(command);
      else setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={title} close={close} busy={busy}>
    <form className="money-form credential-form" onSubmit={submit}>
      <fieldset className="money-form" disabled={busy || !!retry}>
        {children}
        <label>{t("操作原因", "Reason")}
          <input required autoComplete="off" maxLength={400} value={reason}
            placeholder={t("将写入审计记录", "Saved to the audit log")} onChange={event => setReason(event.target.value)} />
        </label>
      </fieldset>
      <CurrentPassword email={email} admin={portfolio?.user.is_admin} />
      {retry && <p role="alert">{t("结果未确认。请重新输入密码重试同一请求，或关闭后核对操作审计。",
        "Outcome unknown. Re-enter your password to retry this request, or close and check the audit log.")}</p>}
      {error && <div className="down" role="alert">{error}</div>}
      <button className="primary" disabled={busy || disabled}>
        {busy ? t("处理中…", "Working…") : t("确认操作", "Confirm action")}
      </button>
    </form>
  </Dialog>;
}

export function AssignRole({ admin, user, close, success }: {
  admin: string; user: { id: string; role: Role; email: string; is_active: boolean };
  close: () => void; success: () => void;
}) {
  const t = useT();
  const [role, setRole] = useState<Role>(user.role);
  return <AdminCommand title={t("分配角色", "Assign role")} email={admin} endpoint={"users/" + encodeURIComponent(user.id) + "/role"}
    close={close} success={success} disabled={user.role === role} prepare={() => ({ previous_role: user.role, role })}>
    <strong>{user.email}</strong>
    <p>{t("当前角色", "Current role")} · {t(...roleLabels[user.role])}</p>
    <label>{t("新角色", "New role")}
      <select value={role} onChange={event => setRole(event.target.value as Role)}>
        {(Object.keys(roleLabels) as Role[]).filter(r => r !== "admin").map(r =>
          <option value={r} key={r} disabled={!user.is_active && r !== "member"}>{t(...roleLabels[r])}</option>)}
      </select>
    </label>
    <p>{t(...rights[role])}</p>
    <p>{t("替换角色会撤销该账户的登录会话、API 令牌和恢复码。", "Changing roles revokes this account’s sessions, API tokens and recovery codes.")}</p>
  </AdminCommand>;
}
