import type { Translate } from "../language";

const messages = {
  diagnosis: ["账户诊断", "Account checkup", "口座診断"],
  compare: ["策略对比", "Compare strategies", "戦略の比較"],
  behavior: ["交易行为", "Trading patterns", "取引行動"],
  diagnosisPrompt: ["诊断我的账户", "Diagnose my account", "口座を診断"],
  comparePrompt: ["对比我的策略", "Compare my strategies", "戦略を比較"],
  behaviorPrompt: ["分析最近 7 天交易行为", "Analyze my trading behavior over the last 7 days", "直近7日間の取引行動を分析"],
  pick: ["指定两条策略", "Choose two strategies", "戦略を2つ選択"],
  choose: ["选择两条个人练习策略，按当前运行批次核对。", "Select two personal strategies to compare their current releases.", "個人の練習戦略を2つ選び、現在のリリースを比較します。"],
  compareNow: ["对比选中策略", "Compare selected strategies", "選択した戦略を比較"],
  pairScope: ["指定策略对比", "Selected strategies", "選択した戦略"],
  rule: ["按各策略当前或最后运行批次统计。各批次的运行时长、预算和持仓成本可能不同。", "Figures cover the current or last release of each strategy. Duration, budget and position costs can differ.", "各戦略の現在または最後のリリースを集計します。期間、予算、取得原価が異なる場合があります。"],
  batch: ["运行批次", "Release", "リリース"],
  fill: ["回查站内成交", "Inspect paper fill", "練習注文の約定を確認"],
  method: ["按 UTC 成交日统计。无成交日跳过，有成交但无净亏损的日期会中断连续亏损。", "Counts use UTC days with fills. Days without fills are skipped. A trading day without a net loss ends a loss streak.", "UTC の約定日で集計。約定のない日は除外し、純損失のない約定日で連続損失は終了します。"],
  lossPeriod: ["最长连续亏损区间", "Longest loss streak", "最長連続損失期間"],
  topDays: ["按成交次数列出最活跃的 5 天，合计覆盖整个时段。", "Showing the five busiest days by fill count. Totals cover the entire period.", "約定数上位5日を表示し、全期間を集計します。"],
  up_shock: ["价格上涨 5% 时权益变动", "Equity change at +5%", "価格が5%上昇した場合の純資産変動"],
  positions: ["敞口品种数", "Markets with exposure", "エクスポージャーのある銘柄数"],
  peak_fills: ["单日最多成交", "Most fills in a day", "1日の最多約定数"],
  peak_share: ["最活跃日成交占比", "Busiest day's share of fills", "最多約定日の割合"],
  loss_streak: ["最长连续亏损成交日数", "Longest losing run in trading days", "最長連続損失約定日数"],
  up_breach: ["同时上涨 5% 时，有练习合约会触及强平阈值。", "A simultaneous 5% rise reaches a simulated liquidation threshold.", "一律5%上昇で練習契約の強制決済水準に達します。"],
  need_pair: ["至少需要两条可核对的个人策略才能对比。", "At least two personal strategies with evidence are needed.", "比較には確認可能な個人戦略が2つ必要です。"],
  incomplete_release: ["部分批次或损益依据不足，缺失值以横线表示。", "Some release or P&L evidence is incomplete. Missing values are shown as dashes.", "リリースまたは損益の記録が不十分です。不明な値は横線で示します。"],
  mixed_symbols: ["所选策略涉及不同交易对，市场表现也会影响损益。", "These strategies trade different markets, which can also affect P&L.", "取引ペアが異なるため、市場の動きも損益に影響します。"],
  few: ["至少一个批次平仓少于 5 次，样本不足以排名。", "At least one release has fewer than five closes. There is too little data to rank strategies.", "少なくとも1つのリリースの決済が5回未満で、順位付けには不十分です。"],
  none: ["所选运行批次尚无可核对的成交。", "No verifiable fills for these releases yet.", "対象リリースに確認可能な約定がまだありません。"],
  clock_gap: ["练习时钟早于已入账记录，无法核对当前持仓或策略状态。", "The simulation clock precedes posted entries. Current positions or strategy status cannot be verified.", "練習時刻が記帳時刻より前のため、現在の保有状況または戦略の状態を確認できません。"],
  evidence_gap: ["部分平仓缺少可靠的损益记录，无法汇总这段时间的表现。请核对原始订单。", "Some closes lack reliable P&L. Review the original orders before assessing this period.", "一部の決済で損益の記録が不十分なため集計できません。元の注文を確認してください。"],
  fee_gap: ["部分成交缺少手续费记录，无法计算对应期间的费用合计或变化。", "Some fills lack fee records. Fee totals and changes for the affected period are unavailable.", "一部の約定で手数料の記録がないため、該当期間の手数料合計や変化は不明です。"],
} as const;

export const insightsJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const insightsText = (t: Translate) => (key: keyof typeof messages) => t(messages[key][0], messages[key][1]);
