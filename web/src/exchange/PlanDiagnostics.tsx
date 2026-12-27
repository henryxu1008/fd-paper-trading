import { EvidenceTime, ExecutionDiagnostics, SourceOrder } from "./ExecutionDiagnostics";
import { amount } from "./format";
import { copyReason, sideLabel, useT, type Translate } from "./language";
import { automationText } from "./locales/automation";
import { diagnosticReason, diagnosticText } from "./locales/diagnostics";
import type { PlanDiagnostic } from "./types";

function decision(row: PlanDiagnostic, t: Translate) {
  const lane = automationText(t)(row.lane === "shadow" ? "trial" : "paper");
  const reason = row.reason !== "SIGNAL" && Object.hasOwn(copyReason, row.reason)
    ? t(...copyReason[row.reason]) : diagnosticReason(row.reason, t);
  return <>{lane}{row.version != null && " v" + row.version} · <b data-state={row.status}>
    {diagnosticText(t)(row.status)}</b> · {reason}</>;
}

function Evidence({ row }: { row: PlanDiagnostic }) {
  const t = useT(), w = diagnosticText(t), a = automationText(t);
  const shadow = row.lane === "shadow";
  const fill = row.status === "filled" || row.status === "partial";
  return <li data-state={row.status}>
    <div className="execution-line">
      <span>{decision(row, t)}</span>
      <EvidenceTime at={row.at} />
    </div>
    <div className="execution-facts">
      {row.bar_end != null && <span>{a("bars")} <EvidenceTime at={row.bar_end} /></span>}
      {row.sample != null && <span>{w("sample")} <EvidenceTime at={row.sample} /></span>}
      {row.depth_event_at !== undefined && <span>{w("depth")} {row.depth_event_at == null
        ? <strong className="gold">{w("unverified")}</strong> : <EvidenceTime at={row.depth_event_at} />}</span>}
      {row.source && <span>{w("source")} <b>{row.source === "public" || row.source === "local_synthetic" || row.source === "binance_spot"
        ? w(row.source) : w("unverified")}</b></span>}
      {row.signal != null && <span>{a("signal")} <b>{amount(row.signal)}</b></span>}
      {row.quantity != null && <span>{a(shadow ? "trialFill" : "filled")} <b>
        {row.side && t(...sideLabel[row.side])} {amount(row.quantity)}</b></span>}
      {row.cash_change != null && <span>{w(shadow ? "shadowCash" : "cash")} <b>{row.cash_change} USDT</b></span>}
      {row.fee != null && <span>{t("手续费", "Fee")} <b>{row.fee} USDT</b></span>}
      {row.release && <span>{w("release")} <code>{row.release}</code></span>}
      {!shadow && row.sequence != null && (fill && Number.isSafeInteger(row.sequence)
        ? <SourceOrder reference={"copy-" + row.sequence}>{w("paperOrder")}</SourceOrder>
        : <span>{w("sequence")} <b>{row.sequence}</b></span>)}
    </div>
  </li>;
}

export function PlanDiagnostics({ history }: { history?: PlanDiagnostic[] }) {
  const t = useT(), w = diagnosticText(t);
  if (!history) return null;
  const [latest] = history;
  if (!latest) return <small className="execution-empty">{w("diagnostics")} · {w("empty")}</small>;
  return <ExecutionDiagnostics headline={<>{w("latest")} · {decision(latest, t)}</>}>
    <span>{w("recent")} · {history.length}</span>
    <ol>{history.map((row, i) => <Evidence key={i} row={row} />)}</ol>
  </ExecutionDiagnostics>;
}
