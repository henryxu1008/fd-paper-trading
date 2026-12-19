import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconActivity, IconChevronLeft, IconChevronRight, IconHistory, IconRefresh, IconUsers } from "@tabler/icons-react";
import { AuditControls, Monitor, type Overview, type AuditParams } from "./Operations";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { validAssetAmount } from "./AssetActions";
import { Dialog } from "./Dialog";
import { amount, utc } from "./format";
import { localError, useT } from "./language";
import { CurrentPassword } from "./PasswordForm";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";

type User = {
  id: string; email: string; is_active: boolean; is_admin: boolean; created_at: number;
  available: string | null; funding: string | null; sessions: number;
};
type Action = "disable" | "enable" | "revoke" | "credit" | "debit";
type Audit = {
  id: number; actor: string; target: string; action: Action | "grant_admin" | "revoke_admin" | "social_hide" | "social_dismiss";
  reason: string; amount?: string | null; time: number;
};
type Users = { total: number; active: number; users: User[]; next: number | null };
type Audits = { items: Audit[]; before: number | null };
const Money = Decimal.clone({ precision: 36 });

// Some ledger values have more significant digits than a JS number can hold.
function balance(value: string | null) {
  if (value == null) return "—";
  const exact = new Money(value);
  return exact.sd() > 15 ? exact.toFixed() : amount(value);
}

const labels: Record<Audit["action"], [string, string]> = {
  disable: ["停用账户", "Disable account"], enable: ["启用账户", "Enable account"],
  revoke: ["撤销登录与 API 令牌", "Revoke sessions and API tokens"],
  credit: ["增加练习金", "Credit practice funds"], debit: ["扣减练习金", "Debit practice funds"],
  grant_admin: ["授予管理员权限", "Grant admin access"], revoke_admin: ["撤销管理员权限", "Revoke admin access"],
  social_hide: ["隐藏社区内容", "Hide community content"], social_dismiss: ["驳回社区举报", "Dismiss report"],
};

function ManageUser({ admin, user, close, success }: {
  admin: string; user: User; close: () => void; success: (action: Action) => void;
}) {
  const t = useT();
  const [action, setAction] = useState<Action | "">("");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [pendingId, setPendingId] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const choices: Action[] = [user.is_active ? "disable" : "enable", "revoke", "credit", "debit"];
  const adjusts = action === "credit" || action === "debit";
  const valid = validAssetAmount(value) && new Money(value).lte(1000000);
  const next = valid && user.funding != null
    ? new Money(user.funding)[action === "credit" ? "plus" : "minus"](value) : undefined;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !action) return;
    if (adjusts && !valid) return setError(t("金额须大于零且不超过 1,000,000，最多 8 位小数。",
      "Enter a positive amount up to 1,000,000 with at most 8 decimal places."));
    if (adjusts && next?.isNegative()) return setError(t("资金账户余额不足。", "Insufficient funding balance."));
    const length = Array.from(reason.trim()).length;
    if (length < 3 || length > 200) return setError(t("请填写 3 至 200 个字符的原因。", "Enter a reason of 3 to 200 characters."));
    const password = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement;
    const request_id = pendingId ?? crypto.randomUUID();
    const body = { action, reason: reason.trim(), password: password.value, request_id, amount: adjusts ? value : undefined };
    password.value = "";
    setBusy(true);
    setError("");
    try {
      await api.post("/exchange/admin/users/" + encodeURIComponent(user.id), body, { timeout: 12000 });
      success(action);
    } catch (err) {
      // A lost response may already have changed the balance. Retry the same command only.
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (!status || status >= 500 || status === 408) setPendingId(request_id);
      else setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={t("管理用户", "Manage user")} close={close} busy={busy}>
    <form className="money-form credential-form" onSubmit={submit}>
      <strong>{user.email}</strong>
      <label>{t("管理操作", "Action")}
        <select required value={action} disabled={busy || !!pendingId} onChange={event => {
          setAction(event.target.value as Action);
          setValue("");
          setError("");
        }}>
          <option value="" disabled>{t("请选择操作", "Choose an action")}</option>
          {choices.map(choice => <option key={choice} value={choice}>{t(...labels[choice])}</option>)}
        </select>
      </label>
      {action === "disable" && <p>{t("停用后将撤销所有登录会话和 API 令牌。",
        "Disabling this account revokes all sessions and API tokens.")}</p>}
      {adjusts && <>
        <label>{t("金额", "Amount")}
          <input inputMode="decimal" maxLength={24} autoComplete="off" required value={value} placeholder="USDT"
            disabled={busy || !!pendingId} onChange={event => setValue(event.target.value)} />
        </label>
        <p>{t("资金账户 · 模拟 USDT", "Funding · Practice USDT")} <b>{balance(user.funding)}</b>
          {next && <> → <b className={action === "credit" ? "up" : "down"}>{next.toFixed()}</b></>}</p>
      </>}
      <label>{t("操作原因", "Reason")}
        <input required autoComplete="off" maxLength={400} value={reason} disabled={busy || !!pendingId}
          placeholder={t("将写入审计记录", "Saved to the audit log")} onChange={event => setReason(event.target.value)} />
      </label>
      <CurrentPassword email={admin} admin />
      {pendingId && <p role="alert">{t("结果未确认。请重新输入密码重试同一请求，或关闭后核对操作审计。",
        "Outcome unknown. Re-enter your password to retry this request, or close and check the audit log.")}</p>}
      {error && <div className="down" role="alert">{error}</div>}
      <button className="primary" disabled={busy || !action}>
        {busy ? t("处理中…", "Working…") : t("确认操作", "Confirm action")}
      </button>
    </form>
  </Dialog>;
}

function AdminConsole({ admin }: { admin: Portfolio["user"] }) {
  const t = useT();
  const [tab, setTab] = useState<"users" | "audit" | "overview">("users");
  const [filters, setFilters] = useState<AuditParams>({});
  const [term, setTerm] = useState("");
  const [q, setQuery] = useState("");
  const [pages, setPages] = useState<number[]>([]);
  const [selected, setSelected] = useState<User>();
  const [notice, setNotice] = useState("");
  const cursor = pages[pages.length - 1];
  const page = useQuery({
    queryKey: ["exchange", "portfolio", "admin", admin.id, tab, tab === "audit" ? filters : q, cursor],
    refetchInterval: tab === "overview" ? 10000 : false,
    gcTime: 0, retry: false,
    queryFn: async ({ signal }) => {
      const config = { signal, timeout: 10000 };
      if (tab === "overview") return (await api.get<Overview>("/exchange/admin/overview", config)).data;
      if (tab === "audit") return (await api.get<Audits>("/exchange/admin/audit", {
        ...config, params: { ...filters, before: cursor },
      })).data;
      return (await api.get<Users>("/exchange/admin/users", { ...config, params: { q: q || undefined, offset: cursor } })).data;
    },
  });
  const refresh = () => void page.refetch();
  const changeTab = (next: typeof tab) => {
    setTab(next);
    setPages([]);
    setNotice("");
  };
  const data = page.data;
  const next = data && ("users" in data ? data.next : "items" in data ? data.before : null);

  return <div className="wallet operator-console">
    <div className="page-top"><h1>{t("管理后台", "Administration")}</h1>
      <a className="outline" href="/support?staff=1">{t("客服工作台", "Support desk")}</a>
      <a className="outline" href="/social?tab=reports">{t("社区举报", "Community reports")}</a>
      <button className="outline" onClick={refresh} disabled={page.isFetching}>
        <IconRefresh size={16} />{t("刷新", "Refresh")}
      </button>
    </div>
    <section className="panel activity">
      <div className="category-tabs">
        <button aria-pressed={tab === "users"} onClick={() => changeTab("users")}><IconUsers size={17} />{t("用户管理", "Users")}</button>
        <button aria-pressed={tab === "audit"} onClick={() => changeTab("audit")}><IconHistory size={17} />{t("操作审计", "Audit log")}</button>
        <button aria-pressed={tab === "overview"} onClick={() => changeTab("overview")}><IconActivity size={17} />{t("运行监控", "Monitor")}</button>
      </div>
      {tab === "audit" && <AuditControls labels={labels} params={filters}
        ready={!page.isError && !!data && "items" in data && data.items.length > 0}
        search={values => { setPages([]); setFilters(values); }} />}
      {tab === "users" && <div className="page-top operator-tools">
        <form onSubmit={event => {
          event.preventDefault();
          setNotice("");
          setPages([]);
          if (term.trim() === q && !pages.length) refresh();
          setQuery(term.trim());
        }}>
          <input aria-label={t("搜索邮箱", "Search by email")} type="search" autoComplete="off" maxLength={320}
            value={term} onChange={event => setTerm(event.target.value)} placeholder={t("搜索邮箱", "Search by email")} />
          <button className="outline">{t("搜索", "Search")}</button>
        </form>
        {data && "users" in data && <p>{t("账户总数", "Accounts")} <b>{data.total}</b> · {t("已启用", "Enabled")} <b>{data.active}</b></p>}
      </div>}
      {notice && <p role="status" className="up">{notice}</p>}
      {page.isError ? <div className="operator-error">
        <p role="alert" className="down">{localError(page.error, t)}</p>
        <button className="outline" onClick={refresh}>{t("重试", "Retry")}</button>
      </div> : !data ? <Loading /> : "worker" in data ? <Monitor value={data} admin={admin.id} /> : "users" in data ? <Table
        columns={[t("用户", "User"), t("状态", "Status"), t("活跃会话", "Sessions"), t("注册日期", "Registered") + " (UTC)",
          t("交易账户余额", "Trading cash") + " (USDT)", t("资金账户", "Funding") + " (USDT)"]}
        rows={data.users.map(user => ({ key: user.id, cells: [
          <div className="operator-user"><span>{user.email}</span>
            {user.is_admin || user.id === admin.id ? <small>{t("管理员", "Admin")}</small>
              : <button className="text-action" onClick={() => { setSelected(user); setNotice(""); }}>{t("管理", "Manage")}</button>}
          </div>,
          user.is_active ? <span className="up">{t("已启用", "Enabled")}</span> : <span className="down">{t("已停用", "Disabled")}</span>,
          user.sessions, utc(user.created_at, true).slice(0, 10), balance(user.available), balance(user.funding),
        ] }))} /> : <Table
        columns={[t("时间", "Time") + " (UTC)", t("管理员", "Administrator"), t("目标账户", "Target account"),
          t("操作", "Action"), t("金额", "Amount") + " (USDT)", t("操作原因", "Reason")]}
        rows={data.items.map(row => ({ key: row.id, cells: [
          utc(row.time, true), row.actor, row.target, labels[row.action] ? t(...labels[row.action]) : row.action,
          amount(row.amount), <span className="operator-reason">{row.reason}</span>,
        ] }))} />}
      <div className="ledger-nav">
        <small>{t("所有金额均为模拟 USDT，无现金价值。", "All amounts are practice USDT with no cash value.")}</small>
        {!!pages.length && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
          <IconChevronLeft size={15} />{t("上一页", "Previous")}
        </button>}
        {!page.isError && next != null && <button className="outline" onClick={() => setPages([...pages, next])}>
          {t("下一页", "Next")}<IconChevronRight size={15} />
        </button>}
      </div>
    </section>
    {selected && <ManageUser admin={admin.email} user={selected} close={() => setSelected(undefined)}
      success={action => {
        setNotice(t("操作已完成", "Action completed") + " · " + selected.email + " · " + t(...labels[action]));
        setSelected(undefined);
        refresh();
      }} />}
  </div>;
}

export default function Admin() {
  const t = useT();
  return <Protected>{({ user }) => user.is_admin ? <AdminConsole key={user.id} admin={user} />
    : <p className="empty" role="alert">{t("仅管理员可访问此页面。", "Administrator access required.")}</p>}</Protected>;
}
