import { Link } from "react-router-dom";
import { IconArrowUpRight } from "@tabler/icons-react";
import { ordersPath, reviewPath, versionsPath, type Evidence, type Fact } from "./assistantEvidence";
import { insightMetric } from "./AssistantInsights";
import { insightsText } from "./locales/insights";
import { metricLabels, words } from "./assistantText";
import { amount, utc } from "./format";
import { productLabel, sideLabel, useT } from "./language";
import { recordText } from "./locales/assistantRecords";
import { Decisions } from "./AssistantResearch";
import { diagnosticReason } from "./locales/diagnostics";
import { qualityText } from "./locales/executionQuality";
import { labels } from "./strategyInputs";
import { strategySummary } from "./strategyLabels";
import { statusLabel } from "./TradeReport";

export function factValue(f?: Fact, magnitude = false) {
  if (!f || f.value == null || f.value === "" || !Number.isFinite(Number(f.value))) return "—";
  const value = amount(magnitude ? Math.abs(Number(f.value)) : f.value);
  return value + (f.unit && f.unit !== "%" ? " " : "") + f.unit;
}

export function Figures({ facts, record }: { facts: Fact[]; record?: Evidence }) {
  const t = useT();
  if (!facts.length) return null;
  return <dl className="ai-figures">{facts.map(f => {
    const color = ["change_pct", "realized_pnl", "shock", "up_shock", "pnl_change"].includes(f.key) ? Math.sign(Number(f.value))
      : f.key === "slippage_bps" ? -Math.sign(Number(f.value)) : 0;
    const label = record?.kind === "order" && f.key === "price" ? recordText(t)("avg")
      : metricLabels[f.key] ? t(...metricLabels[f.key]) : insightMetric(t, f.key);
    return <div key={f.key}><dt>{label}</dt>
      <dd className={color > 0 ? "up" : color < 0 ? "down" : ""}>{factValue(f)}</dd></div>;
  })}</dl>;
}

function RecordDetails({ record: r }: { record: Evidence }) {
  const t = useT(), w = words(t), text = recordText(t);
  if (r.kind === "day") return <strong>{r.reference} · {text(r.reason)}</strong>;
  if (r.kind === "strategy") return <>
    <strong>{r.symbol} · {strategySummary(r.template, r.params, t)} · v{r.version}</strong>
    <p>{text(r.status)} · {w("decision")} · {r.reason === "no_evidence" ? text(r.reason) : diagnosticReason(r.reason, t)}</p>
    <p>{w("rules")} · {text(r.template)}</p>
    {r.decisions && <Decisions plan={r} />}
    <details>
      <summary>{w("params")}</summary>
      <dl>{Object.entries(r.params).map(([key, value]) => <div key={key}>
        <dt>{labels[key] ? t(...labels[key]) : key}</dt><dd>{amount(value)}</dd></div>)}</dl>
    </details>
  </>;
  const status = Object.hasOwn(statusLabel, r.status) ? t(...statusLabel[r.status as keyof typeof statusLabel]) : "—";
  return <>
    <strong>{r.symbol} · {t(...productLabel[r.product])} {r.side && t(...sideLabel[r.side])} · {status}</strong>
    <p className={["liquidated", "partial", "adverse", "missing_price"].includes(r.reason) ? "ai-warning" : ""}>
      {text(r.reason)}{r.benchmark && " · " + qualityText(t)(r.benchmark)}
    </p>
  </>;
}

export function Records({ records, comparison = false }: { records: Evidence[]; comparison?: boolean }) {
  const t = useT(), w = words(t);
  const plans = records.filter((r): r is Extract<Evidence, {kind: "strategy"}> => r.kind === "strategy");
  if (!records.length) return null;
  return <section className="ai-records" aria-label={w("records")}>
    <h3>{w("records")} · {records.length} <small>UTC</small></h3>
    {comparison && !!plans.length && <div className="ai-matrix">
      <table>
        <thead><tr><th>{w("compare")}</th>{plans.map(r =>
          <th key={r.reference}>{r.symbol} · v{r.version}<small>{r.reference.slice(0, 8)}</small></th>)}</tr></thead>
        <tbody>{["budget", "fills", "closed", "fees", "realized_pnl"].map(key =>
          <tr key={key}><th scope="row">{t(...metricLabels[key])}</th>{plans.map(r => {
            const fact = r.facts.find(f => f.key === key);
            const color = key === "realized_pnl" && fact ? Math.sign(Number(fact.value)) : 0;
            return <td key={r.reference} className={color > 0 ? "up" : color < 0 ? "down" : ""}>{factValue(fact)}</td>;
          })}</tr>)}</tbody>
      </table>
    </div>}
    <ol>{records.map(r => {
      const [path, action] = r.kind === "order" ? [ordersPath(r.symbol, r.reference), w("toOrders")]
        : r.kind === "strategy" ? [versionsPath(r.reference), w("toPlan")]
        : [reviewPath(r.symbol, r.at, r.at), w("toReview")];
      return <li key={r.kind + r.reference}>
        <RecordDetails record={r} />
        {comparison && r.kind === "strategy"
          ? <p className="ai-release">{insightsText(t)("batch")} · <code>{r.release ?? "—"}</code></p>
          : <Figures facts={r.facts} record={r} />}
        <div className="ai-source">
          {r.kind !== "day" && <small><time>{utc(r.at, true)}</time> · <code>{r.reference}</code></small>}
          {r.kind === "strategy" && r.fill_order && /^copy-[1-9]\d*$/.test(r.fill_order) &&
            <Link className="gold" to={"/orders?order_id=" + r.fill_order}>{insightsText(t)("fill")}<IconArrowUpRight size={14} /></Link>}
          <Link className="gold" to={path}>{action}<IconArrowUpRight size={14} /></Link>
        </div>
      </li>;
    })}</ol>
  </section>;
}
