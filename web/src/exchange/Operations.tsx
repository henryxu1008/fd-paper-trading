import { useState, type FormEvent } from "react";
import { CsvButton } from "./CsvButton";
import { utc } from "./format";
import { useT } from "./language";
import type { ServiceData, MonitorAccess } from "./ServiceDesk";
import { RuntimePanel, type Platform } from "./RuntimePanel";
import { SiteChecks, OrderWindow, type OrderSample } from "./SiteChecks";
import type { Acceptance } from "./venueModel";
import "./operations.css";

export interface Overview extends ServiceData {
  platform?: Platform;
  acceptance?: Acceptance;
  order_window?: OrderSample;
  time: number; source: string;
  worker: {
    status: "ok" | "starting" | "stopped" | "delayed" | "error"; failures: number;
    last: null | { at: number; duration_ms: number; wallets: number | null; failures: number };
  };
  counts: Record<string, number>;
  quotes: Record<string, number>;
}

export function Monitor({ value, admin, access }: { value: Overview; admin: string; access: MonitorAccess }) {
  const t = useT();
  const { counts: c, worker, quotes: q } = value;
  const cycle = worker.last;
  const status = {
    ok: t("运行正常", "Running"), starting: t("启动中", "Starting"), stopped: t("已停止", "Stopped"),
    delayed: t("处理延迟", "Delayed"), error: t("处理异常", "Errors"),
  };
  const groups = [
    { title: t("后台撮合", "Settlement worker"), rows: [
      [t("最近完成时间", "Last cycle") + " · UTC", cycle ? utc(cycle.at) : "—"],
      [t("处理耗时", "Duration"), cycle ? cycle.duration_ms + " ms" : "—"],
      [t("本轮处理钱包", "Wallets processed"), cycle?.wallets ?? "—"],
      [t("本轮失败 / 启动后累计", "Failures this cycle / since start"), (cycle?.failures ?? "—") + " / " + worker.failures],
    ] },
    { title: t("行情覆盖", "Market coverage"), rows: [
      [t("可交易", "Open"), q.open], [t("休市", "Closed"), q.closed],
      [t("等待或过期", "Waiting or stale"), q.stale], [t("无报价", "Unavailable"), q.unavailable],
    ] },
    { title: t("委托与自动执行", "Orders and automation"), rows: [
      [t("挂单 / 合约及期权持仓", "Orders / derivatives positions"), c.pending + " / " + c.positions],
      [t("运行中 / 已暂停", "Running / paused"), c.running + " / " + c.paused],
      [t("卖出或退出中", "Selling or exiting"), c.selling],
      [t("价格预警", "Price alerts"), c.alerts],
    ] },
    { title: t("测试账户账户", "Practice accounts"), rows: [
      [t("账户总数", "Accounts"), c.accounts], [t("已启用", "Enabled"), c.enabled],
      [t("活跃会话", "Sessions"), c.sessions], [t("公开策略", "Public strategies"), c.publications],
    ] },
  ];
  return <section className="ops-monitor">
    <div><b className={worker.status === "ok" ? "up" : "down"}>{status[worker.status]}</b>
      {value.source === "public" || value.source === "trial_quotes" ? t("公开行情", "Public quotes") : t("合成行情", "Synthetic")}
      <small>{utc(value.time, true)} UTC · {t("每 10 秒更新", "Updates every 10s")}</small>
    </div>
    <div className="ops-groups">{groups.map(group => <section key={group.title}>
      <h2>{group.title}</h2><dl>{group.rows.map(([key, count]) =>
        <div key={key}><dt>{key}</dt><dd>{count}</dd></div>)}</dl>
    </section>)}</div>
    {value.order_window && <OrderWindow sample={value.order_window} canExport={access.exportMetrics} />}
    {value.acceptance && <details className="site-release">
      <summary>{t("发布验收", "Release checks")} · {value.acceptance.checks.filter(c => c.status === "passed").length}
        {" / "}{value.acceptance.checks.length} · {value.acceptance.complete
          ? t("现场记录齐全", "Field evidence complete") : t("仍需现场核验", "Field verification required")}</summary>
      <SiteChecks matrix={value.acceptance} />
    </details>}
    {value.platform && <RuntimePanel platform={value.platform} admin={admin} status={status}
      access={access} incidents={value.incidents} quality={value.quality} />}
  </section>;
}

export type AuditParams = Record<string, string>;
export function AuditControls({ labels, params, search, ready }: {
  labels: Record<string, [string, string]>; params: AuditParams; search: (value: AuditParams) => void; ready: boolean;
}) {
  const t = useT();
  const [edited, setEdited] = useState(false);
  const [range, setRange] = useState({ start: params.start ?? "", end: params.end ?? "" });
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const applied = Object.fromEntries(Array.from(fields, ([k, v]) => [k, String(v).trim()] as const).filter(([, v]) => v));
    search(applied);
    setEdited(false);
  }
  return <div className="ops-tools">
    <form onSubmit={apply} onChange={() => setEdited(true)}>
      <input type="search" name="q" maxLength={320} autoComplete="off" defaultValue={params.q}
        aria-label={t("管理员或目标账户", "Admin or target")} placeholder={t("管理员或目标账户", "Admin or target")} />
      <select aria-label={t("操作类型", "Action type")} name="action" defaultValue={params.action}>
        <option value="">{t("全部操作", "All actions")}</option>
        {Object.entries(labels).map(([key, words]) => <option value={key} key={key}>{t(...words)}</option>)}
      </select>
      <label>{t("开始日期", "Start date")} UTC<input type="date" name="start" max={range.end || undefined}
        value={range.start} onChange={e => setRange({ ...range, start: e.target.value })} /></label>
      <label>{t("结束日期", "End date")} UTC<input type="date" name="end" min={range.start || undefined}
        value={range.end} onChange={e => setRange({ ...range, end: e.target.value })} /></label>
      <button className="outline">{t("筛选", "Filter")}</button>
    </form>
    {!edited && ready && <CsvButton report="admin/audit" params={params} name="audit" />}
    <small>{edited ? t("应用筛选后可导出。", "Apply filters to export.") :
      t("导出全部匹配记录，最多 10,000 条。", "Export all matching records, up to 10,000.")}</small>
  </div>;
}
