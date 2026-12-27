import { IconPlus, IconTrash } from "@tabler/icons-react";
import { amount } from "./format";
import { useT } from "./language";
import { defaults, labels, sample, type Definition } from "./strategyInputs";
import { templateName } from "./strategyLabels";
import type { Draft, StrategyDraft, readPlan } from "./researchModel";
import type { Market } from "./types";

export function initialMember(definition: Definition, market?: Market, weight = ""): StrategyDraft {
  return { template: definition.id, weight, values: sample(definition, defaults(definition, market)) };
}

interface Props {
  draft: Draft;
  templates: Definition[];
  market?: Market;
  split: ReturnType<typeof readPlan>["split"];
  update: (changes: Partial<Draft>) => void;
}

export function ResearchStrategies({ draft, templates, market, split, update }: Props) {
  const t = useT();
  const { members } = draft;
  const basket = members.length > 1;
  const add = () => {
    const next = templates.find(d => !members.some(row => row.template === d.id)) ?? templates[0];
    const weight = Math.max(1, Math.floor(split[0].weight / 2));
    update({ members: [...members, initialMember(next, market, String(weight))] });
  };
  return <>
    <label><span>{t("策略预算", "Strategy budget")} · USDT</span>
      <input inputMode="decimal" value={draft.budget} maxLength={16} onChange={e => update({ budget: e.target.value.trim() })} /></label>
    {basket && <p>{t("预算和成交量上限按权重分配。首个策略使用剩余权重，每组独立选参。",
      "Weights split the budget and volume cap. The first strategy gets the remainder. Each grid is optimized separately.")}</p>}
    {draft.symbols.length > 1 && <p>{t("各策略预算按品种均分。其他品种按首根开盘价折算为等值数量。",
      "Each strategy splits its budget evenly across markets. Other sizes use equivalent value at the first open.")}</p>}
    <p>{t("用逗号分隔候选值，例如 8, 10, 12。多个参数会交叉组合。",
      "Separate candidates with commas, e.g. 8, 10, 12. Each combination is tested.")}</p>
    {members.map(({ template, values, weight }, i) => {
      const definition = templates.find(d => d.id === template);
      const change = (patch: Partial<StrategyDraft>) => update({
        members: members.map((row, n) => n === i ? { ...row, ...patch } : row),
      });
      const label = t("策略", "Strategy") + " #" + (i + 1);
      return <div key={i} className={"research-member" + (basket ? " grouped" : "")} role="group" aria-label={label}>
        {basket && <div className="research-member-head">
          <b>{label}</b>
          <span>{amount(split[i].budget)} USDT</span>
          {i > 0 && <button type="button" aria-label={t("移除策略", "Remove strategy") + " #" + (i + 1)}
            className="icon-button" onClick={() => update({ members: members.filter((_, n) => n !== i) })}>
            <IconTrash size={16} />
          </button>}
        </div>}
        <div className={basket ? "research-member-row" : undefined}>
          <label>{t("策略模板", "Template")}
            <select value={template} onChange={e => {
              const next = templates.find(d => d.id === e.target.value)!;
              const initial = initialMember(next, market);
              change({ template: next.id, values: { ...initial.values, quantity: values.quantity } });
            }}>
              {!definition && <option value={template} disabled>{t("此模板已不可用。", "This template is unavailable.")}</option>}
              {templates.map(d => <option value={d.id} key={d.id}>{templateName(d.id, t)}</option>)}
            </select>
          </label>
          {basket && <label>{t("权重", "Weight")} · %
            <input type="number" min={1} max={99} step={1} readOnly={i === 0}
              value={i ? weight : split[0].weight} onChange={e => change({ weight: e.target.value })} />
          </label>}
        </div>
        {definition && <div className="strategy-parameters">
          {Object.keys(definition.params).map(k => <label key={k}><span>
            {t(...labels[k])}{k === "quantity" && " · " + (market?.base ?? draft.symbols[0])}</span>
            <input value={values[k] ?? ""} maxLength={420}
              onChange={e => change({ values: { ...values, [k]: e.target.value } })} />
          </label>)}
        </div>}
      </div>;
    })}
    {members.length < 4 && <button type="button" className="outline" onClick={add}>
      <IconPlus size={15} />{t("添加策略", "Add strategy")}</button>}
  </>;
}
