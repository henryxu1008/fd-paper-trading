import { IconArrowUpRight, IconClock, IconPencil, IconRefresh } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { findings, words } from "./assistantText";
import { amount, utc } from "./format";
import { provider as sourceName } from "./historyData";
import { useT } from "./language";
import { labels } from "./strategyInputs";
import { templateName } from "./strategyLabels";
import { ordersPath, reviewPath, versionsPath, type Turn } from "./assistantEvidence";
import { factValue, Figures, Records } from "./AssistantRecords";
import { insightsText } from "./locales/insights";
import { FocusLabel, insightFinding } from "./AssistantInsights";
import { AssistantResearch } from "./AssistantResearch";
import { recordText } from "./locales/assistantRecords";

function References({ turn }: { turn: Turn }) {
  const t = useT(), w = words(t);
  const { answer, focus } = turn;
  const paths = {
    market: answer.symbol ? "/trade/" + encodeURIComponent(answer.symbol) : "/markets",
    portfolio: "/wallet", strategies: "/strategies",
    orders: ordersPath(answer.symbol, focus?.kind === "order"
      ? answer.records?.find(r => r.kind === "order")?.reference ?? focus.reference : undefined),
    plans: versionsPath(focus?.kind === "strategy" ? focus.reference : undefined),
  };
  if (!answer.citations.length) return null;
  const comparisons = answer.citations.filter(c => c.source === "review");
  return <div className="ai-refs">
    <h3><IconClock size={15} />{w("refs")} · UTC</h3>
    {answer.citations.map((citation, i) => {
      const { source, at, start, provider } = citation;
      const to = source === "review" ? reviewPath(answer.symbol, start, at)
        : source === "orders" && citation.reference ? ordersPath(answer.symbol, citation.reference) : paths[source];
      const period = source === "review" && comparisons.length > 1
        ? " · " + (citation === comparisons[0] ? w("current")
          : answer.intent === "behavior" ? insightsText(t)("lossPeriod") : w("prior")) : "";
      return <Link key={i} to={to}>
        <span>{w(source)}{period}{citation.sequence != null && " #" + citation.sequence}{provider && " · " + sourceName(provider, t)} <IconArrowUpRight size={14} /></span>
        <time>{start != null && utc(start, true) + " → "}{utc(at, true)}</time>
      </Link>;
    })}
    {comparisons.length > 0 && <small>{recordText(t)("dates")}</small>}
  </div>;
}

export function AssistantAnswer({ turn, owner, edit, repeat }: {
  turn: Turn; owner: string; edit: () => void; repeat: () => void;
}) {
  const t = useT(), w = words(t);
  const { answer, question } = turn;
  const { draft, symbol, intent, engine, facts } = answer;
  return <article className="ai-answer">
    <header>
      <div><h2>{w(intent)}{symbol && " · " + symbol}</h2>
        <small>{w(answer.source === "local_synthetic" ? "synthetic" : "publicData")} · {utc(answer.at, true)} UTC</small></div>
      <span className="ai-engine">{w(engine === "ollama" ? engine : "local")}</span>
    </header>
    <blockquote>{question}
      {turn.focus && <small><FocusLabel target={turn.focus} /></small>}
    </blockquote>
    {engine === "fallback" && <p className="ai-warning">{w("fallback")}</p>}
    <div className="ai-takeaways">{answer.findings.map(key => {
      const insight = insightFinding(t, intent, key);
      if (insight) return <span key={key} className={key === "truncated" ? undefined : "ai-warning"}>{insight} </span>;
      if (key === "truncated") return <span key={key}>{recordText(t)(intent === "explain"
        ? "truncatedPlans" : intent === "review" || intent === "report" ? "truncatedDays" : "truncatedOrders")} </span>;
      const pair = findings[key];
      if (!pair) return null;
      const warning = ["breach", "stale", "unavailable", "unsupported", "invalid", "flagged", "missing_price", "read_only", "paper_only"].includes(key);
      return <span key={key} className={warning ? "ai-warning" : undefined}>
        {t(...pair).replace(/\{(\w+)\}/g, (_, name) => factValue(facts.find(f => f.key === name), true))}{" "}
      </span>;
    })}</div>
    <Figures facts={facts} />
    {answer.research && <AssistantResearch research={answer.research} />}
    {facts.some(f => f.key === "prior_pnl") && <small>{w("comparison")}</small>}
    {(intent === "orders" || intent === "anomalies") && !turn.focus && <small>{w("orderRange")}</small>}
    {intent === "behavior" && !!answer.records?.length && <small>{insightsText(t)("method")}</small>}
    {intent === "compare" && !!answer.records?.length && <small>{insightsText(t)("rule")}</small>}
    {answer.records && <Records records={answer.records} comparison={intent === "compare"} />}
    {intent === "strategy" && draft && <section className="ai-draft">
      <h3>{templateName(draft.template, t)} · {draft.symbol}</h3>
      <dl><div><dt>{w("budget")}</dt><dd>{amount(draft.budget)} USDT</dd></div>
        {Object.entries(draft.params).map(([key, value]) => <div key={key}>
          <dt>{labels[key] ? t(...labels[key]) : key}</dt><dd>{amount(value)}</dd>
        </div>)}</dl>
      <Link className="primary" to="/strategies" state={{ owner, draft }}>
        {w("replay")}<IconArrowUpRight size={17} /></Link>
    </section>}
    <References turn={turn} />
    <footer><button onClick={edit}><IconPencil size={16} />{w("edit")}</button>
      <button onClick={repeat}><IconRefresh size={16} />{w("again")}</button>
    </footer>
  </article>;
}
