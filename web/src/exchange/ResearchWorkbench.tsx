import { useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconLock, IconRefresh } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useExchange } from "./data";
import { signed, tone, utc } from "./format";
import { useT } from "./language";
import type { FrozenRun } from "./researchLock";
import type { Report } from "./researchModel";
import { templateName } from "./strategyLabels";
import "./researchWorkbench.css";

interface Status {
  state: "unknown" | "checking" | "calculating" | "saving" | "saved";
  experiment_lock?: string;
  id?: string;
  version?: number;
}

export function FrozenStudy({ owner, run, pending, start, unlock, open }: {
  owner: string; run: FrozenRun; pending: boolean; start: () => void; unlock: () => void; open: (id: string) => void;
}) {
  const t = useT();
  const receipt = useQuery({
    queryKey: ["exchange", "research-receipt", owner, run.request_id], enabled: run.submitted,
    queryFn: async ({ signal }) => (await api.get<Status>("/exchange/research/requests/" + run.request_id,
      { signal, timeout: 9000 })).data,
    retry: false, gcTime: 0, refetchInterval: query => {
      const state = query.state.data?.state;
      return pending || (state && state !== "saved" && state !== "unknown") ? 1500 : false;
    },
  });
  const { data } = receipt;
  const state = data?.state;
  const saved = data?.state === "saved" && data.experiment_lock === run.experiment_lock && data.id;
  const busy = pending || state === "checking" || state === "calculating" || state === "saving";
  const label = state === "calculating" ? t("正在回放并核验时序", "Replaying and checking timing")
    : state === "saving" ? t("正在保存报告", "Saving report")
    : pending || state === "checking" ? t("正在核对实验输入", "Checking inputs")
    : !run.submitted ? t("实验已锁定", "Experiment locked")
    : receipt.isError ? t("查询失败，请重新核对。", "Status unavailable. Check again.")
    : !data ? t("正在查询回执", "Checking receipt")
    : saved ? t("报告已保存", "Report saved") + " · v" + data.version
    : state === "saved" ? t("回执与实验不匹配", "Receipt does not match")
    : t("尚未确认结果", "Result unconfirmed");
  return <div className="study-recovery">
    <h3 role="status"><IconLock size={17} aria-hidden />{label}</h3>
    <code>{run.experiment_lock}</code>
    {run.submitted && !busy && !saved && <p>
      {t("服务中断后可按原请求号重新计算。已保存的报告会直接返回，解锁不会取消服务器任务。",
        "After an interruption, resume with the same request ID. Saved results are reused. Unlocking does not cancel server work.")}
    </p>}
    <div className="research-actions">
      {saved ? <button type="button" className="primary" disabled={pending} onClick={() => open(saved)}>
        {t("查看已保存报告", "View saved report")}
      </button> : <button type="button" className="primary" onClick={start}
        disabled={busy || (run.submitted && (receipt.isError || state !== "unknown" || receipt.isFetching))}>
        {run.submitted ? t("按原请求继续", "Resume request") : t("运行锁定实验", "Run locked experiment")}
      </button>}
      {run.submitted && <button type="button" className="outline" onClick={() => void receipt.refetch()}
        disabled={receipt.isFetching}><IconRefresh size={15} aria-hidden />{t("查询回执", "Check receipt")}</button>}
      <button type="button" className="outline" disabled={pending || (busy && !receipt.isError)} onClick={unlock}>
        {t("解锁并编辑", "Unlock to edit")}
      </button>
    </div>
  </div>;
}

export function ResearchChecks({ report }: { report: Report }) {
  const t = useT();
  const { audit } = report.result;
  if (!audit) return null;
  return <details className="study-checks">
    <summary>{t("实验核验", "Experiment checks")} · {audit.protocol} · {audit.experiment.slice(0, 12)}</summary>
    <dl className="strategy-stats">
      <div><dt>{t("样本外窗口总数", "Test windows")}</dt><dd>{audit.windows}</dd></div>
      <div><dt>{t("截断复算次数", "Prefix replays")}</dt><dd>{audit.prefixes}</dd></div>
      <div><dt>{t("已核验成交", "Verified fills")}</dt><dd>{audit.fills}</dd></div>
    </dl>
    <p>{t("每个策略按窗口移除后半段行情，复核前段权益与成交。单根窗口跳过此检查。逐笔核对信号到成交的延迟。",
      "Each strategy replays the first half of each window without later bars and checks equity and fills. Single-bar windows are skipped. Every fill is checked against its signal delay.")}</p>
    {!audit.windows && <p className="gold">{t("样本内选参仍有偏差，未做样本外验证。",
      "In-sample selection is biased. No out-of-sample test was run.")}</p>}
    <small>{t("实验指纹", "Experiment fingerprint")}</small><code>{audit.experiment}</code>
    <small>{t("结果指纹", "Result fingerprint")}</small><code>{audit.output}</code>
  </details>;
}

export function StrategyMonitor() {
  const t = useT();
  const { portfolio, walletFailed, stale } = useExchange();
  const plans = portfolio?.copies?.filter(p => p.origin === "strategy") ?? [];
  const active = plans.filter(p => p.status === "RUNNING");
  const paused = plans.filter(p => p.status === "PAUSED");
  const delayed = active.filter(p => !p.fresh || p.last_bar < Math.floor((portfolio?.time ?? 0) / 14400) * 14400);
  const offline = walletFailed || stale || !portfolio;
  return <details className="study-monitor">
    <summary>
      {t("模拟策略监控", "Paper strategy monitor")}
      {offline ? <span className="gold">{t("等待账户同步", "Waiting for account sync")}</span>
        : <span>{t("运行中", "Running")} {active.length} · {t("已暂停", "Paused")} {paused.length}
          {delayed.length > 0 && <b className="gold"> · {t("待更新", "Pending update")} {delayed.length}</b>}</span>}
    </summary>
    {!offline && plans.map(p => <div key={p.id}>
      <strong>{p.symbol} · {p.template && templateName(p.template, t)} {p.version && "v" + p.version}</strong>
      <span className={delayed.includes(p) ? "gold" : undefined}>
        {p.status === "PAUSED" ? t("已暂停", "Paused") : p.status !== "RUNNING" ? t("退出中", "Exiting")
          : delayed.includes(p) ? t("待更新", "Pending update") : t("运行中", "Running")}
      </span>
      <span className={tone(Number(p.pnl))}>{signed(Number(p.pnl))} USDT</span>
      <time>{t("已处理至", "Processed through")} {utc(p.last_bar, true)} UTC</time>
    </div>)}
    {!offline && !plans.length && <p>{t("还没有运行中的策略。", "No strategies running yet.")}</p>}
    <nav>
      <Link to="/strategies?tab=mine">{t("管理模拟策略", "Manage paper strategies")}<IconArrowUpRight size={15} /></Link>
      <Link to="/strategies?tab=versions">{t("策略版本", "Strategy versions")}<IconArrowUpRight size={15} /></Link>
    </nav>
  </details>;
}
