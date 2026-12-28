import { amount, signed, tone } from "./format";
import { useT, type Translate } from "./language";
import { templateName } from "./strategyLabels";
import { type Member, type Validation } from "./researchModel";

const flags: Record<Validation["flags"][number], [string, string]> = {
  in_sample: ["选参与评估使用同一份数据，表现可能偏高。", "Selection and scoring share data, so performance may be overstated."],
  few_windows: ["有效窗口少于 3 个，稳定性证据不足。", "Fewer than three active windows give limited evidence of stability."],
  no_trades: ["没有训练和验证都发生成交的窗口。", "No window has fills in both training and testing."],
  selection_bias: ["多组候选中择优会增加偶然选中高收益参数的机会。", "Searching multiple candidates increases the chance of a lucky winner."],
  degradation: ["训练期表现较好，样本外的日均收益下降。", "Average daily returns fell out of sample after promising training results."],
  unstable: ["至少一半的相邻窗口更换了入选参数。", "The selected parameters changed across at least half of adjacent windows."],
};

export const memberName = (m: Member, index: number, t: Translate) => "#" + (index + 1) + " " + templateName(m.template, t);

function Risk({ validation: v }: { validation: Validation }) {
  const t = useT();
  return <div className="research-risk">
    <h3>{t("过拟合风险", "Overfitting risk")}</h3>
    <dl className="strategy-stats">
      <div><dt>{t("候选参数组", "Candidates")}</dt><dd>{v.candidates}</dd></div>
      {v.mode !== "in_sample" && <>
        <div><dt>{t("有效窗口", "Active windows")}</dt><dd>{v.active_windows} / {v.windows}</dd></div>
        <div><dt>{t("参数切换次数", "Selection changes")}</dt><dd>{v.windows > 1 ? v.switches : "—"}</dd></div>
        <div><dt>{t("日均收益差（百分点）", "Daily return gap (pp)")}</dt>
          <dd>{v.mean_gap_pp == null ? "—" : signed(v.mean_gap_pp, 4)}</dd></div>
      </>}
    </dl>
    {v.mode !== "in_sample" && <p>{t("按训练期减验证期计算日均收益差，仅对两期均有成交的窗口取平均。",
      "Average of training minus test daily returns across windows with fills in both periods.")}</p>}
    {v.flags.length > 0
      ? <ul>{v.flags.map(flag => <li key={flag}>{t(...flags[flag])}</li>)}</ul>
      : <p>{t("当前规则未触发预警，仍需用新数据验证。", "No flags under these checks. Validate on fresh data.")}</p>}
  </div>;
}

export function ResearchValidation({ members, active, select }: {
  members?: Member[]; active: number; select: (index: number) => void;
}) {
  const t = useT();
  if (!members?.length) return <p>{t("旧报告未记录过拟合风险指标。", "This older report has no overfitting diagnostics.")}</p>;
  return <>
    {members.length > 1 && <>
      <h2>{t("策略组合", "Strategy portfolio")}</h2>
      <p>{t("总览显示组合表现。选择策略，查看该组的过拟合风险、验证窗口及排名。",
        "The overview covers the portfolio. Select a strategy to inspect its risk, windows and ranking.")}</p>
      <div className="research-components">
        {members.map((m, i) => <button key={i} aria-pressed={i === active} onClick={() => select(i)}>
          <b>{memberName(m, i, t)} · {m.weight_pct}%</b>
          <small>{amount(m.budget)} USDT · {t("成交笔数", "Trades")} {m.stats.trade_count}</small>
          <span>{t("收益率", "Return")} <strong className={tone(m.stats.return_pct)}>{signed(m.stats.return_pct)}%</strong></span>
          {m.contribution_pp != null && <span>{t("组合贡献（百分点）", "Contribution (pp)")}{" "}
            <strong className={tone(m.contribution_pp)}>{signed(m.contribution_pp, 4)}</strong></span>}
        </button>)}
      </div>
    </>}
    <Risk validation={members[active].validation} />
  </>;
}
