import { useState } from "react";
import { IconActivity, IconChartBar, IconArrowsDiff, IconListCheck } from "@tabler/icons-react";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { useT, type Translate } from "./language";
import { researchText } from "./locales/assistantResearch";
import { insightsText } from "./locales/insights";
import { words } from "./assistantText";
import type { Answer, Focus } from "./assistantEvidence";
import { templateName } from "./strategyLabels";
import { amount } from "./format";
import { recordText } from "./locales/assistantRecords";

export function FocusLabel({ target }: { target: Focus }) {
  const t = useT(), w = words(t);
  return target.kind === "pair"
    ? <span>{insightsText(t)("pairScope")} <code>{target.ids.map(id => id.slice(0, 8)).join(" / ")}</code></span>
    : <span>{w(target.kind === "order" ? "orderScope" : "planScope")} <code>{target.reference}</code></span>;
}

export function InsightTools({ busy, ask }: { busy: boolean; ask: (prompt: string, target?: Focus) => void }) {
  const t = useT(), w = insightsText(t);
  const { portfolio, walletFailed } = useExchange();
  const plans = portfolio?.copies?.filter(p => p.origin === "strategy" && p.template) ?? [];
  const [selected, pick] = useState<string[]>();
  const disabled = busy || walletFailed;
  return <div className="ai-insights">
    <button disabled={busy} onClick={() => ask(w("diagnosisPrompt"))}><IconActivity size={17} />{w("diagnosis")}</button>
    <button disabled={busy} onClick={() => ask(w("behaviorPrompt"))}><IconChartBar size={17} />{w("behavior")}</button>
    <button disabled={busy} onClick={() => ask(w("comparePrompt"))}><IconArrowsDiff size={17} />{w("compare")}</button>
    {plans.length >= 2 && <button disabled={disabled} onClick={() => pick([])}>
      <IconListCheck size={17} />{w("pick")}
    </button>}
    {selected && <Dialog title={w("pick")} close={() => pick(undefined)}>
      <div className="money-form ai-compare-select">
        <p>{w("choose")}</p>
        {plans.map(p => <label key={p.id}>
          <input type="checkbox" checked={selected.includes(p.id)}
            disabled={disabled || (selected.length === 2 && !selected.includes(p.id))}
            onChange={e => pick(e.target.checked ? [...selected, p.id] : selected.filter(x => x !== p.id))} />
          <span>{p.symbol} · {templateName(p.template!, t)} · v{p.version ?? "—"}
            <small>{recordText(t)(p.status)} · {amount(p.budget)} USDT · {p.id.slice(0, 8)}</small>
          </span>
        </label>)}
        <button className="primary" disabled={disabled || selected.length !== 2 || selected.some(id => !plans.some(p => p.id === id))}
          onClick={() => {
            pick(undefined);
            ask(w("comparePrompt"), { kind: "pair", ids: [selected[0], selected[1]] });
          }}>{w("compareNow")} ({selected.length}/2)</button>
      </div>
    </Dialog>}
  </div>;
}

export function insightFinding(t: Translate, intent: Answer["intent"], key: string) {
  const w = insightsText(t);
  switch (key) {
    case "trend_period": return researchText(t)(key);
    case "up_breach": case "need_pair": case "incomplete_release": case "mixed_symbols": case "clock_gap": case "evidence_gap": case "fee_gap":
      return w(key);
    case "small_sample": return intent === "compare" ? w("few") : undefined;
    case "no_fills": return intent === "compare" ? w("none") : undefined;
    case "truncated":
      if (intent === "behavior") return w("topDays");
      if (intent === "compare") return recordText(t)("truncatedPlans");
      if (intent === "diagnosis") return recordText(t)("truncatedDays");
  }
}

export function insightMetric(t: Translate, key: string) {
  switch (key) {
    case "up_shock": case "positions": case "peak_fills": case "peak_share": case "loss_streak":
      return insightsText(t)(key);
    default: return key;
  }
}
