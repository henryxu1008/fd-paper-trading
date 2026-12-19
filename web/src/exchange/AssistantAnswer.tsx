import { IconArrowUpRight, IconClock, IconPencil, IconRefresh } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { findings, metricLabels, words } from "./assistantText";
import { amount, utc } from "./format";
import { provider as sourceName } from "./historyData";
import { useT } from "./language";
import { labels } from "./strategyInputs";
import { templateName } from "./strategyLabels";
import type { Market, StrategySpec } from "./types";

type Fact = { key: string; value: string; unit: string };
type Citation = {
  source: "market" | "portfolio" | "review" | "strategies"; at: number;
  start: number | null; provider: Market["source"] | "local_synthetic" | null;
};
export type Answer = {
  intent: "market" | "portfolio" | "review" | "strategy" | "unknown";
  at: number; symbol: string | null; engine: "local" | "ollama" | "fallback";
  source: "local_synthetic" | "public"; facts: Fact[]; findings: string[];
  draft: StrategySpec | null; citations: Citation[];
};
export type Turn = { question: string; symbol: string; answer: Answer };

function factValue(f?: Fact, magnitude = false) {
  if (!f || f.value == null || f.value === "") return "—";
  const value = amount(magnitude ? Math.abs(Number(f.value)) : f.value);
  return value + (f.unit && f.unit !== "%" ? " " : "") + f.unit;
}

function References({ answer }: { answer: Answer }) {
  const t = useT(), w = words(t);
  const paths = {
    market: answer.symbol ? "/trade/" + encodeURIComponent(answer.symbol) : "/markets",
    portfolio: "/wallet", review: "/review", strategies: "/strategies",
  };
  if (!answer.citations.length) return null;
  return <div className="ai-refs">
    <h3><IconClock size={15} />{w("refs")} · UTC</h3>
    {answer.citations.map(({ source, at, start, provider }, i) => <Link key={i} to={paths[source]}>
      <span>{w(source)}{provider && " · " + sourceName(provider, t)} <IconArrowUpRight size={14} /></span>
      <time>{start != null && utc(start, true) + " → "}{utc(at, true)}</time>
    </Link>)}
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
        <small>{w(answer.source === "public" ? "publicData" : "synthetic")} · {utc(answer.at, true)} UTC</small></div>
      <span className="ai-engine">{w(engine === "ollama" ? engine : "local")}</span>
    </header>
    <blockquote>{question}</blockquote>
    {engine === "fallback" && <p className="ai-warning">{w("fallback")}</p>}
    <div className="ai-takeaways">{answer.findings.map(key => {
      const pair = findings[key];
      if (!pair) return null;
      const warning = ["breach", "stale", "unavailable", "unsupported", "invalid"].includes(key);
      return <span key={key} className={warning ? "ai-warning" : undefined}>
        {t(...pair).replace(/\{(\w+)\}/g, (_, name) => factValue(facts.find(f => f.key === name), true))}{" "}
      </span>;
    })}</div>
    {!!facts.length && <dl className="ai-figures">{facts.map(f => {
      const color = ["change_pct", "realized_pnl", "shock"].includes(f.key) ? Math.sign(Number(f.value)) : 0;
      return <div key={f.key}><dt>{metricLabels[f.key] ? t(...metricLabels[f.key]) : f.key}</dt>
        <dd className={color > 0 ? "up" : color < 0 ? "down" : ""}>{factValue(f)}</dd></div>;
    })}</dl>}
    {draft && <section className="ai-draft">
      <h3>{templateName(draft.template, t)} · {draft.symbol}</h3>
      <dl><div><dt>{w("budget")}</dt><dd>{amount(draft.budget)} USDT</dd></div>
        {Object.entries(draft.params).map(([key, value]) => <div key={key}>
          <dt>{labels[key] ? t(...labels[key]) : key}</dt><dd>{amount(value)}</dd>
        </div>)}</dl>
      <Link className="primary" to="/strategies" state={{ owner, draft }}>
        {w("replay")}<IconArrowUpRight size={17} /></Link>
    </section>}
    <References answer={answer} />
    <footer><button onClick={edit}><IconPencil size={16} />{w("edit")}</button>
      <button onClick={repeat}><IconRefresh size={16} />{w("again")}</button>
    </footer>
  </article>;
}
