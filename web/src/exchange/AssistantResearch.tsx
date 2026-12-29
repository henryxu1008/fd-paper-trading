import { IconArrowUpRight } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { reviewPath, type Attribution, type Evidence, type Exposure, type Research, type Trend } from "./assistantEvidence";
import { metricLabels } from "./assistantText";
import { amount, tone, utc } from "./format";
import { useT } from "./language";
import { PlanDiagnostics } from "./PlanDiagnostics";
import { diagnosticText } from "./locales/diagnostics";
import { insightsText } from "./locales/insights";
import { researchText } from "./locales/assistantResearch";

function TrendEvidence({ trend }: { trend: Trend }) {
  const w = researchText(useT());
  return <section className="ai-research">
    <h3>{w("trend")} · <span className={tone(trend.change_pct)}>{amount(trend.change_pct)}%</span></h3>
    <p>{w(trend.direction)}</p>
    <small>{utc(trend.start, true)} → {utc(trend.end, true)} UTC</small>
    <dl>
      <div><dt>SMA 5</dt><dd>{amount(trend.sma5)} {trend.unit}</dd></div>
      <div><dt>SMA 20</dt><dd>{amount(trend.sma20)} {trend.unit}</dd></div>
      <div><dt>RSI 14</dt><dd>{amount(trend.rsi14)}</dd></div>
    </dl>
    <details>
      <summary>{w("closes")} · {trend.unit}</summary>
      <small>{w("method")}</small>
      <ol>{trend.closes.map((price, i) => <li key={i}>
        <time>{utc(trend.start + i * 60)}</time> <b>{amount(price)}</b>
      </li>)}</ol>
    </details>
  </section>;
}

function ExposureEvidence({ data }: { data: Exposure }) {
  const t = useT(), w = researchText(t);
  return <section className="ai-research">
    <h3>{w("exposure")}</h3>
    <p>{w("gross")} · {amount(data.gross)} USDT</p>
    <small>{utc(data.at, true)} UTC · {diagnosticText(t)("sequence")} #{data.sequence}</small>
    {data.rows.map(row => <div className="ai-instrument" key={row.symbol}>
      <strong>{row.symbol} · {amount(row.share)}%</strong>
      <meter aria-label={row.symbol} value={Number(row.share)} max="100" />
      <small>{amount(row.gross)} USDT · {t(...metricLabels.price)} {amount(row.mark)} {row.unit}</small>
      <dl>
        <div><dt>{t(...metricLabels.shock)}</dt><dd className={tone(row.down)}>{amount(row.down)} USDT</dd></div>
        <div><dt>{insightsText(t)("up_shock")}</dt><dd className={tone(row.up)}>{amount(row.up)} USDT</dd></div>
      </dl>
    </div>)}
    <small>{w("weighting")}</small>
    <Link className="gold" to="/stress">{w("stress")} <IconArrowUpRight size={14} /></Link>
  </section>;
}

function AttributionEvidence({ data }: { data: Attribution }) {
  const t = useT(), w = researchText(t);
  return <section className="ai-research">
    <h3>{w("attribution")} · USDT</h3>
    <small>{utc(data.start, true)} → {utc(data.at, true)} UTC</small>
    {data.rows.map(row => <div className="ai-instrument" key={row.symbol}>
      <Link className="gold" to={reviewPath(row.symbol, data.start, data.at)}>{row.symbol} <IconArrowUpRight size={14} /></Link>
      <small>{t(...metricLabels.fills)} {row.fills} · {t(...metricLabels.closed)} {row.closed}</small>
      <dl>
        <div><dt>{t(...metricLabels.realized_pnl)}</dt>
          <dd className={row.realized_pnl ? tone(row.realized_pnl) : ""}>{amount(row.realized_pnl)}</dd></div>
        <div><dt>{t(...metricLabels.fees)}</dt><dd>{amount(row.fees)}</dd></div>
      </dl>
    </div>)}
    <small>{w("net")}</small>
  </section>;
}

export function Decisions({ plan }: { plan: Extract<Evidence, { kind: "strategy" }> }) {
  const t = useT(), w = researchText(t);
  const closed = Number(plan.facts.find(f => f.key === "closed")?.value);
  const fills = Number(plan.facts.find(f => f.key === "fills")?.value);
  const missing = !plan.release || (closed > 0 && !plan.facts.some(f => f.key === "realized_pnl"))
    || (fills > 0 && !plan.facts.some(f => f.key === "fees"));
  return <>
    {plan.release && <p className="ai-release">{insightsText(t)("batch")} · <code>{plan.release}</code></p>}
    {(missing || closed < 5) && <p className="ai-warning">{w(missing ? "receiptGap" : closed ? "fewCloses" : "noClose")}</p>}
    {!!plan.decisions?.length && <PlanDiagnostics history={plan.decisions} />}
  </>;
}

export function AssistantResearch({ research }: { research: Research }) {
  const w = researchText(useT());
  const { trend, exposure, attribution } = research;
  // Omitted means this question did not request that evidence. A null
  // projection indicates an observed gap, never an inferred zero.
  return <>
    {trend === null ? <p className="ai-warning">{w("noTrend")}</p> : trend && <TrendEvidence trend={trend} />}
    {exposure === null ? <p className="ai-warning">{w("noExposure")}</p> : exposure && <ExposureEvidence data={exposure} />}
    {attribution === null ? <p className="ai-warning">{w("noAttribution")}</p> : attribution && <AttributionEvidence data={attribution} />}
  </>;
}
