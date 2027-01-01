import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { IconActivity, IconChartHistogram, IconSpeakerphone, IconChevronLeft, IconChevronRight, IconHistory, IconRefresh, IconUsers } from "@tabler/icons-react";
import { AuditControls, Monitor, type Overview, type AuditParams } from "./Operations";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { validAssetAmount } from "./AssetActions";
import { AdminCommand, AssignRole, rights, roleLabels } from "./AdminCommand";
import { serviceDeskLabel } from "./locales/serviceDesk";
import { Analytics, type AnalyticsReport } from "./Analytics";
import { Governance, type Content } from "./Governance";
import { usePortal, portalKey, type Role, type Portal } from "./portal";
import { amount, utc } from "./format";
import { localError, useT } from "./language";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";
import { invitationsKey, TrialInvitations } from "./TrialInvitations";
import { useTrial } from "./TrialProvider";
import { trialLabel } from "./locales/trial";
import { identityText, isIdentityReason } from "./locales/identityReview";
import { nileText } from "./locales/nile";
import { realFundingText } from "./locales/realFunding";
import { optionText } from "./locales/timedOptions";
import { TimedOptionSettings } from "./TimedOptions";
import { pages as routes } from "./routes";

type User = {
  id: string; email: string; is_active: boolean; is_admin: boolean; role: Role; created_at: number;
  available: string | null; funding: string | null; sessions: number;
};
type Action = "disable" | "enable" | "revoke" | "credit" | "debit";
type Audit = {
  id: number; actor: string; target: string; action: Action | "grant_admin" | "revoke_admin" | "social_hide" | "social_dismiss"
    | "social_restore" | "social_uphold" | "trial_invite" | "trial_revoke"
    | "set_role" | "settings" | "announcement" | "activity" | "analytics_export" | "audit_export"
    | "incident_acknowledge" | "incident_handle" | "incident_verify" | "metrics_export" | "capacity_export"
    | "identity_review" | "identity_material_view" | "timed_option_terms";
  reason: string; change: string; amount?: string | null; time: number;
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
  trial_invite: trialLabel("invite"), trial_revoke: trialLabel("revoke"),
  incident_acknowledge: serviceDeskLabel("incident_acknowledge"), incident_handle: serviceDeskLabel("incident_handle"),
  incident_verify: serviceDeskLabel("incident_verify"), metrics_export: serviceDeskLabel("metrics_export"),
  capacity_export: serviceDeskLabel("capacity_export"),
  identity_review: ["实名认证审核", "Identity review"],
  identity_material_view: ["查看身份材料", "Viewed identity materials"],
  timed_option_terms: ["期权盈利比例", "Option profit rates"],
  disable: ["停用账户", "Disable account"], enable: ["启用账户", "Enable account"],
  revoke: ["撤销登录与 API 令牌", "Revoke sessions and API tokens"],
  credit: ["增加账户额度", "Credit account balance"], debit: ["扣减账户额度", "Debit account balance"],
  grant_admin: ["授予管理员权限", "Grant admin access"], revoke_admin: ["撤销管理员权限", "Revoke admin access"],
  set_role: ["分配角色", "Assign role"], settings: ["运营配置", "Venue settings"],
  announcement: ["编辑公告", "Edit announcement"], activity: ["编辑活动", "Edit event"],
  analytics_export: ["导出经营分析", "Export analytics"], audit_export: ["导出审计记录", "Export audit records"],
  social_hide: ["隐藏社区内容", "Hide community content"], social_dismiss: ["驳回社区举报", "Dismiss report"],
  social_restore: ["解除社区隐藏", "Lift content restriction"], social_uphold: ["维持社区隐藏", "Uphold content restriction"],
};

function ManageUser({ admin, user, close, success }: {
  admin: string; user: User; close: () => void; success: (action: Action) => void;
}) {
  const t = useT();
  const [action, setAction] = useState<Action | "">("");
  const [value, setValue] = useState("");
  const choices: Action[] = [user.is_active ? "disable" : "enable", "revoke", "credit", "debit"];
  const adjusts = action === "credit" || action === "debit";
  const valid = validAssetAmount(value) && new Money(value).lte(1000000);
  const next = valid && user.funding != null
    ? new Money(user.funding)[action === "credit" ? "plus" : "minus"](value) : undefined;

  function prepare() {
    if (adjusts && !valid) return t("金额须大于零且不超过 1,000,000，最多 8 位小数。",
      "Enter a positive amount up to 1,000,000 with at most 8 decimal places.");
    if (adjusts && next?.isNegative()) return t("资金账户余额不足。", "Insufficient funding balance.");
    return { action, amount: adjusts ? value : undefined };
  }
  return <AdminCommand title={t("管理用户", "Manage user")} email={admin} endpoint={"users/" + encodeURIComponent(user.id)}
    close={close} disabled={!action} success={() => action && success(action)} prepare={prepare}>
      <strong>{user.email}</strong>
      <label>{t("管理操作", "Action")}
        <select required value={action} onChange={event => {
          setAction(event.target.value as Action);
          setValue("");
        }}>
          <option value="" disabled>{t("请选择操作", "Choose an action")}</option>
          {choices.map(choice => <option key={choice} value={choice}>{t(...labels[choice])}</option>)}
        </select>
      </label>
      {action === "disable" && <p>{t("停用后将清除后台角色并撤销所有登录会话和 API 令牌。",
        "Disabling this account removes its staff role and revokes all sessions and API tokens.")}</p>}
      {adjusts && <>
        <label>{t("金额", "Amount")}
          <input inputMode="decimal" maxLength={24} autoComplete="off" required value={value} placeholder="USDT"
            onChange={event => setValue(event.target.value)} />
        </label>
        <p>{t("资金账户 · USDT", "Funding · USDT")} <b>{balance(user.funding)}</b>
          {next && <> → <b className={action === "credit" ? "up" : "down"}>{next.toFixed()}</b></>}</p>
      </>}
  </AdminCommand>;
}

function AdminConsole({ admin, portal }: { admin: Portfolio["user"]; portal: Portal }) {
  const t = useT();
  const trialAdmin = useTrial() && admin.is_admin && portal.role === "admin";
  const cache = useQueryClient();
  const can = (key: Portal["permissions"][number]) => portal.permissions.includes(key);
  const tabs = [
    { key: "users", label: t("用户管理", "Users"), icon: IconUsers },
    { key: "operations", label: t("活动与公告", "Events and announcements"), icon: IconSpeakerphone },
    { key: "analytics", label: t("经营分析", "Business analytics"), icon: IconChartHistogram },
    { key: "audit", label: t("操作审计", "Audit log"), icon: IconHistory },
    { key: "runtime", label: t("运行监控", "Monitor"), icon: IconActivity },
  ] as const;
  const visible = tabs.filter(tab => can(tab.key));
  const [requested, setTab] = useState<typeof tabs[number]["key"]>();
  const tab = visible.find(item => item.key === requested)?.key ?? visible.at(0)?.key;
  const [days, setDays] = useState(7);
  const [assign, setAssign] = useState<User>();
  const [filters, setFilters] = useState<AuditParams>({});
  const [term, setTerm] = useState("");
  const [q, setQuery] = useState("");
  const [pages, setPages] = useState<number[]>([]);
  const [selected, setSelected] = useState<User>();
  const [notice, setNotice] = useState("");
  const [optionSettings, showOptionSettings] = useState(false);
  const cursor = pages[pages.length - 1];
  const page = useQuery({
    queryKey: ["exchange", "portfolio", "admin", admin.id, portal.role, tab,
      tab === "audit" ? filters : tab === "analytics" ? days : q, cursor],
    enabled: !!tab, refetchInterval: tab === "runtime" ? 10000 : false,
    gcTime: 0, retry: false,
    queryFn: async ({ signal }) => {
      const config = { signal, timeout: 10000 };
      if (tab === "operations") return (await api.get<Content>("/exchange/admin/content", {
        ...config, params: { before: cursor },
      })).data;
      if (tab === "analytics") return (await api.get<AnalyticsReport>("/exchange/admin/analytics", {
        ...config, params: { days },
      })).data;
      if (tab === "runtime") return (await api.get<Overview>("/exchange/admin/overview", config)).data;
      if (tab === "audit") return (await api.get<Audits>("/exchange/admin/audit", {
        ...config, params: { ...filters, before: cursor },
      })).data;
      return (await api.get<Users>("/exchange/admin/users", { ...config, params: { q: q || undefined, offset: cursor } })).data;
    },
  });
  const refresh = () => {
    void cache.invalidateQueries({ queryKey: portalKey(admin.id) });
    if (tab === "users" && trialAdmin) void cache.invalidateQueries({ queryKey: invitationsKey(admin.id) });
    if (tab) void page.refetch();
  };
  const changeTab = (next: typeof tab) => {
    setTab(next);
    setPages([]);
    setNotice("");
  };
  const data = page.data;
  const next = data && ("users" in data ? data.next : "items" in data ? data.before : null);

  return <div className="wallet operator-console">
    <div className="page-top"><h1>{t("管理后台", "Administration")}</h1>
      <span className="gov-role" title={t(...rights[portal.role])}>{t(...roleLabels[portal.role])}</span>
      {admin.is_admin && <Link className="outline" to={routes.adminIdentity}>{identityText(t)("console")}</Link>}
      {admin.is_admin && <Link className="outline" to={routes.adminNile}>{nileText(t)("admin")}</Link>}
      {admin.is_admin && <Link className="outline" to={routes.adminNile + "?view=withdrawals"}>{nileText(t)("withdrawTitle")}</Link>}
      {admin.is_admin && <Link className="outline" to={routes.adminRealFunding}>{realFundingText(t)("title")}</Link>}
      {trialAdmin && <button className="outline" aria-expanded={optionSettings}
        onClick={() => showOptionSettings(open => !open)}>{optionText(t)("settings")}</button>}
      {can("support") && <a className="outline" href="/support?staff=1">{t("客服工作台", "Support desk")}</a>}
      {can("moderation") && <a className="outline" href="/social?tab=reports">{t("社区举报", "Community reports")}</a>}
      <button className="outline" onClick={refresh} disabled={page.isFetching}>
        <IconRefresh size={16} />{t("刷新", "Refresh")}
      </button>
    </div>
    {trialAdmin && optionSettings && <section className="panel activity" aria-label={optionText(t)("settings")}>
      <TimedOptionSettings />
    </section>}
    {!tab ? <p>{t(...rights[portal.role])}</p> : <section className="panel activity">
      <div className="category-tabs">
        {visible.map(({ key, label, icon: Icon }) => <button key={key} aria-pressed={key === tab} onClick={() => changeTab(key)}>
          <Icon size={17} />{label}
        </button>)}
      </div>
      {tab === "audit" && <AuditControls labels={labels} params={filters}
        ready={can("audit_export") && !page.isError && !!data && "items" in data && data.items.length > 0}
        search={values => { setPages([]); setFilters(values); }} />}
      {tab === "users" && trialAdmin && <TrialInvitations admin={admin} refresh={refresh} />}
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
      </div> : !data ? <Loading /> : "totals" in data ? <Analytics data={data} changeDays={setDays} canExport={can("analytics_export")} />
        : "now" in data ? <Governance data={data} settings={portal.settings} email={admin.email} refresh={() => {
          setNotice(t("操作已完成", "Action completed"));
          if (pages.length) {
            setPages([]);
            void cache.invalidateQueries({ queryKey: portalKey(admin.id) });
          } else refresh();
        }} />
        : "worker" in data ? <Monitor value={data} admin={admin.id} access={{
          manage: can("incident_manage"), exportMetrics: can("metrics_export"), email: admin.email,
          refresh: () => { setNotice(t("操作已完成", "Action completed")); refresh(); },
        }} /> : "users" in data ? <Table
        columns={[t("用户", "User"), t("状态", "Status"), t("活跃会话", "Sessions"), t("注册日期", "Registered") + " (UTC)",
          t("交易账户余额", "Trading cash") + " (USDT)", t("资金账户", "Funding") + " (USDT)"]}
        rows={data.users.map(user => ({ key: user.id, cells: [
          <div className="operator-user"><span>{user.email}</span>
            {user.role !== "member" && <small>{t(...roleLabels[user.role])}</small>}
            {!user.is_admin && user.id !== admin.id && <button className="text-action" onClick={() => { setSelected(user); setNotice(""); }}>{t("管理", "Manage")}</button>}
            {can("roles") && !user.is_admin && user.id !== admin.id && (user.is_active || user.role !== "member") &&
              <button className="text-action" onClick={() => { setAssign(user); setNotice(""); }}>{t("分配角色", "Assign role")}</button>}
          </div>,
          user.is_active ? <span className="up">{t("已启用", "Enabled")}</span> : <span className="down">{t("已停用", "Disabled")}</span>,
          user.sessions, utc(user.created_at, true).slice(0, 10), balance(user.available), balance(user.funding),
        ] }))} /> : <Table
        columns={[t("时间", "Time") + " (UTC)", t("管理员", "Administrator"), t("目标账户", "Target account"),
          t("操作", "Action"), t("金额", "Amount") + " (USDT)", t("操作原因", "Reason")]}
        rows={data.items.map(row => ({ key: row.id, cells: [
          utc(row.time, true), row.actor, row.target,
          <span>{labels[row.action] ? t(...labels[row.action]) : row.action}
            {row.change && <small className="gov-change">{row.change}</small>}
          </span>,
          amount(row.amount), <span className="operator-reason">{row.action === "identity_review" && isIdentityReason(row.reason)
            ? identityText(t)(row.reason) : row.reason}</span>,
        ] }))} />}
      <div className="ledger-nav">
        <small>{t("所有金额均为USDT，无现金价值。", "All amounts are USDT with no cash value.")}</small>
        {!!pages.length && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
          <IconChevronLeft size={15} />{t("上一页", "Previous")}
        </button>}
        {!page.isError && next != null && <button className="outline" onClick={() => setPages([...pages, next])}>
          {t("下一页", "Next")}<IconChevronRight size={15} />
        </button>}
      </div>
    </section>}
    {assign && <AssignRole admin={admin.email} user={assign} close={() => setAssign(undefined)} success={() => {
      setAssign(undefined);
      setNotice(t("操作已完成", "Action completed") + " · " + assign.email + " · " + t("分配角色", "Assign role"));
      refresh();
    }} />}
    {selected && <ManageUser admin={admin.email} user={selected} close={() => setSelected(undefined)}
      success={action => {
        setNotice(t("操作已完成", "Action completed") + " · " + selected.email + " · " + t(...labels[action]));
        setSelected(undefined);
        refresh();
      }} />}
  </div>;
}

function Authorized({ user }: { user: Portfolio["user"] }) {
  const t = useT();
  const portal = usePortal(user.id);
  if (!portal.data) return <Loading retry={portal.retry} />;
  return portal.permissions.length
    ? <AdminConsole key={user.id + portal.data.role} admin={user} portal={portal.data} />
    : <p className="empty" role="alert">{t("仅管理员和获授权的工作人员可访问此页面。", "Administrator or staff access required.")}</p>;
}

export default function Admin() {
  return <Protected>{({ user }) => <Authorized user={user} />}</Protected>;
}
