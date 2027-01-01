import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconActivity, IconDownload, IconChevronRight } from "@tabler/icons-react";
import { api } from "../api/client";
import { useSessionMutation } from "./sessionMutation";
import { IncidentBoard, ServiceQuality, SpanList, type Span, type MonitorAccess, type ServiceData } from "./ServiceDesk";
import { downloadBlob, exportError } from "./CsvButton";
import { useT } from "./language";
import { fmt, utc } from "./format";

type Status = "ok" | "starting" | "stopped" | "delayed" | "error";
type Job = {
  status: Status; duration_ms: number; last_ok: number | null; runs: number; skipped: number; failures: number;
  max_duration_ms?: number; max_start_gap_ms?: number; overruns?: number;
};
const elapsed = (ms?: number) => ms != null && Number.isFinite(ms) ? fmt(ms, 0) + " ms" : "—";
export interface Platform {
  jobs: Record<string, Job>; alerts: string[];
  services?: {
    external: boolean; api_age: number | null; worker_age: number | null;
    due: number; unqueued: number; overdue: number;
    depth: number; oldest: number; processed: number; failed: number; alerts: string[];
  };
  compute: Record<string, { busy: number; capacity: number }>;
  cache: Record<string, { hits: number; misses: number; size: number; capacity: number }>;
}
function Traces({ admin, trace }: { admin: string; trace: string }) {
  const t = useT();
  const [selected, select] = useState(trace);
  const [key, edit] = useState(trace);
  const result = useQuery({
    queryKey: ["exchange", "portfolio", "admin", admin, "traces", selected], gcTime: 0, retry: false,
    queryFn: async ({ signal }) => (await api.get<{items: Span[]}>("/exchange/admin/traces", {
      params: selected ? { trace_id: selected } : {}, signal,
    })).data.items,
  });
  function open(trace: string) { select(trace); edit(trace); }
  return <div className="runtime-traces">
    <form className="runtime-tools" onSubmit={event => {
      event.preventDefault();
      if (key === selected) void result.refetch();
      else open(key);
    }}>
      <input aria-label={t("链路编号", "Trace ID")} placeholder={t("链路编号", "Trace ID")}
        value={key} onChange={e => edit(e.target.value.trim().toLowerCase())} pattern="[0-9a-f]{32}" />
      <button className="outline">{key ? t("查看链路", "View trace") : t("刷新", "Refresh")}</button>
      {selected && <button type="button" className="outline" onClick={() => open("")}>
        {t("返回最近记录", "Back to recent")}
      </button>}
    </form>
    {result.isPending ? <small>{t("加载中…", "Loading…")}</small> :
      result.isError ? <small className="down">{t("处理异常", "Errors")}</small> :
      !result.data.length ? <small>{t("暂无链路记录", "No traces recorded")}</small> :
      <SpanList rows={result.data} open={open} selected={!!selected} />}
  </div>;
}

export function RuntimePanel({ platform, admin, status, quality, incidents, access }: ServiceData & {
  platform: Platform; admin: string; status: Record<Status, string>; access: MonitorAccess;
}) {
  const t = useT();
  const [trace, toggle] = useState<{ id: string; selection: number }>();
  const anchor = useRef<HTMLDivElement>(null);
  function inspect(id: string) {
    toggle(prev => ({ id, selection: (prev?.selection ?? 0) + 1 }));
    requestAnimationFrame(() => anchor.current?.scrollIntoView({ block: "center" }));
  }
  const download = useSessionMutation({
    mutationFn: async () => (await api.get<Blob>("/exchange/admin/metrics", { responseType: "blob", timeout: 12000 })).data,
    onSuccess: data => downloadBlob(data, "metrics.prom"),
  });
  const labels: Record<string, string> = {
    settlement: t("后台撮合", "Settlement worker"), accounting: t("资金对账", "Reconciliation"),
    queue_retention: t("队列日志清理", "Queue log retention"),
    supervision: t("服务监测", "Service monitoring"), worker: t("对账进程", "Reconciliation worker"),
    scheduler: t("主调度器", "Scheduler"), queue: t("对账队列", "Reconciliation queue"),
    database: t("数据库", "Database"), recovery: t("待核验还原", "Pending recovery review"),
    reconciliation: t("账务差异", "Ledger discrepancy"),
    publish: t("行情发布", "Quote publishing"), comparisons: t("独立比价", "Independent quotes"),
    references: t("参考行情", "Reference prices"), retention: t("行情清理", "Quote retention"),
    lease: t("主调度器", "Scheduler"), feed: t("可用行情", "Price availability"),
    archive: t("数据归档", "Data archive"), scan: t("参数扫描", "Parameter scan"),
    research: t("量化回测", "Research"), preview: t("策略预览", "Strategy preview"),
    assistant: t("AI 交易助手", "AI assistant"),
    webhooks: t("Webhook 投递", "Webhook delivery"),
    private_streams: t("私有推送", "Private stream"),
    credentials: t("系统凭据检查", "System credential check"),
    venue: t("外部订单核对", "External order reconciliation"),
    demo_cleanup: t("测试账户演练恢复", "Demo rehearsal recovery"),
    market: t("行情", "Markets"), account: t("账户估值", "Account valuation"),
  };
  const { services } = platform;
  const alerts = Array.from(new Set([...platform.alerts, ...services?.alerts ?? []]));
  const age = (seconds: number | null) => seconds === null ? "—" : seconds + " s";
  return <section className="runtime-panel">
    <div className="runtime-tools"><h2><IconActivity size={18} />{t("任务调度", "Scheduled jobs")}</h2>
      {!alerts.length && <span className="up">{t("暂无告警", "No alerts")}</span>}
      {access.exportMetrics && <button type="button" className="outline" disabled={download.isPending} onClick={() => download.mutate()}>
        <IconDownload size={16} />{t("导出指标", "Export metrics")}
      </button>}
      {download.isError && <span className="down" role="alert">{exportError(download.error, t)}</span>}
    </div>
    {!!alerts.length && <p role="alert" className="down">
      {t("故障告警", "Service alert")} · {alerts.map(name => labels[name] ?? name).join(" / ")}
    </p>}
    {incidents && <IncidentBoard rows={incidents} labels={labels} access={access} />}
    {quality && <ServiceQuality value={quality} inspect={inspect} />}
    <div ref={anchor}>
      <button type="button" className="outline runtime-expand" aria-expanded={trace !== undefined}
        onClick={() => toggle(trace ? undefined : { id: "", selection: 0 })}>
        <IconChevronRight size={16} />{t("请求链路", "Request traces")}
      </button>
      {trace !== undefined && <Traces key={trace.selection} admin={admin} trace={trace.id} />}
    </div>
    {services && <div className="ops-groups">
      <section><h2>{services.external ? t("独立对账进程", "External worker") : t("内置对账", "Embedded worker")}</h2>
        <dl><div><dt>{t("服务心跳", "API heartbeat age")}</dt><dd>{age(services.api_age)}</dd></div>
          <div><dt>{t("对账心跳", "Worker heartbeat age")}</dt><dd>{age(services.worker_age)}</dd></div></dl>
      </section>
      <section><h2>{labels.queue}</h2><dl>
        <div><dt>{t("到期钱包", "Wallets due")}</dt><dd>{services.due}</dd></div>
        <div><dt>{t("到期未入队", "Due but unqueued")}</dt><dd>{services.unqueued}</dd></div>
        <div><dt>{t("最长超期", "Longest overdue")}</dt><dd>{age(services.overdue)}</dd></div>
        <div><dt>{t("排队任务", "Queued jobs")}</dt><dd>{services.depth}</dd></div>
        <div><dt>{t("最长等待", "Oldest job")}</dt><dd>{age(services.oldest)}</dd></div>
        <div><dt>{t("处理次数", "Attempts")}</dt><dd>{services.processed}</dd></div>
        <div><dt>{t("失败次数", "Failures")}</dt><dd>{services.failed}</dd></div>
      </dl></section>
    </div>}
    <div className="runtime-jobs">{Object.entries(platform.jobs).map(([name, job]) =>
      <article key={name}><header><strong>{labels[name] ?? name}</strong>
        <span className={job.status === "ok" ? "up" : "down"}>{status[job.status]}</span></header>
        <dl>{[
          [t("最近成功", "Last success"), job.last_ok ? utc(job.last_ok) + " UTC" : "—"],
          [t("本次耗时", "Last duration"), job.runs ? elapsed(job.duration_ms) : "—"],
          [t("最长耗时", "Longest run"), job.runs ? elapsed(job.max_duration_ms) : "—"],
          [t("最长启动间隔", "Longest start gap"), job.runs > 1 ? elapsed(job.max_start_gap_ms) : "—"],
          [t("超周期次数", "Runs over interval"), fmt(job.overruns, 0)],
          [t("运行次数", "Runs"), fmt(job.runs, 0)], [t("跳过", "Skipped"), fmt(job.skipped, 0)],
          [t("失败次数", "Failures"), fmt(job.failures, 0)],
        ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      </article>)}</div>
    <div className="ops-groups">
      <section><h2>{t("任务占用", "Compute slots")}</h2><dl>{Object.entries(platform.compute).map(([name, pool]) =>
        <div key={name}><dt>{labels[name] ?? name}</dt><dd>{pool.busy} / {pool.capacity}</dd></div>)}</dl></section>
      <section><h2>{t("缓存命中率", "Cache hit rate")}</h2><dl>{Object.entries(platform.cache).map(([name, cache]) => {
        const total = cache.hits + cache.misses;
        return <div key={name}><dt>{labels[name] ?? name}</dt>
          <dd>{total ? (100 * cache.hits / total).toFixed(1) + "%" : "—"} <small>({cache.hits}/{total})</small></dd></div>;
      })}</dl></section>
    </div>
  </section>;
}
