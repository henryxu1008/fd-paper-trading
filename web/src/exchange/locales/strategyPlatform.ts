import type { Translate } from "../language";

const messages = {
  batch: ["组合调度", "Portfolio controls", "一括操作"],
  strategyId: ["策略编号", "Strategy ID", "戦略 ID"],
  budget: ["策略总预算", "Total budget", "合計予算"],
  pause: ["批量暂停", "Pause strategies", "一括停止"],
  resume: ["批量恢复", "Resume strategies", "一括再開"],
  pauseConfirm: ["确认批量暂停", "Confirm batch pause", "一括停止を確認"],
  resumeConfirm: ["确认批量恢复", "Confirm batch resume", "一括再開を確認"],
  pick: ["选择要操作的个人练习策略。选中项将一起生效。", "Choose personal paper strategies. All selected changes apply together.", "対象の個人練習戦略を選択してください。変更はまとめて適用されます。"],
  all: ["全选可操作策略", "Select all eligible strategies", "操作可能な戦略をすべて選択"],
  selected: ["已选策略", "Selected strategies", "選択した戦略"],
  pauseHint: ["暂停后保留持仓和预算，止盈止损仍会执行。", "Pausing keeps holdings and budget. Stops and take profits remain active.", "停止後も保有と予算は維持され、利確と損切りは引き続き有効です。"],
  resumeHint: ["从下一根收盘 K 线恢复，不补发暂停期间的信号。每恢复一个策略占用一次当日交易额度。", "Resume at the next bar close. Missed signals are skipped. Each resumed strategy uses one daily order slot.", "次の確定足から再開し、停止中のシグナルは実行しません。再開した戦略ごとに当日の注文枠を1回分使います。"],
  changed: ["账户流水或策略状态已变化，请关闭后重新选择。", "The ledger or strategy state changed. Close and select again.", "口座履歴または戦略の状態が変わりました。閉じて選択し直してください。"],
  unavailable: ["策略版本或流水信息不完整，请刷新后重试。", "Incomplete strategy or ledger data. Refresh and try again.", "戦略または口座履歴の情報が不足しています。更新してもう一度お試しください。"],
  attribution: ["版本收益归因", "Performance by release", "リリース別損益"],
  open: ["查看收益归因", "Show performance", "損益を表示"],
  close: ["收起收益归因", "Hide performance", "損益を閉じる"],
  method: ["按成交时运行的版本分组，同一版本回退后单独统计。已实现净损益在卖出时确认，已含手续费。", "Fills belong to the release running at execution. Rollbacks are separate. Realized P&L is booked on sales and includes fees.", "約定時のリリース別に集計し、同じ版へのロールバックも別に扱います。実現損益は売却時に確定し、手数料を含みます。"],
  totals: ["本页涉及的运行批次累计值", "Lifetime totals for releases on this page", "このページのリリースごとの累計"],
  unverified: ["版本依据不足", "Unverified release", "リリース未確認"],
  realized: ["已实现净损益", "Realized net P&L", "実現純損益"],
  details: ["成交明细", "Fill details", "約定明細"],
  receipt: ["回查成交", "View fill", "約定を確認"],
  empty: ["这个策略尚无站内成交。", "No paper fills for this strategy yet.", "この戦略にはまだ練習注文の約定がありません。"],
  snapshot: ["截至成交流水", "Through fill", "集計対象の最終約定"],
  older: ["更早的成交", "Older fills", "以前の約定"],
  latest: ["刷新最新成交", "Refresh latest fills", "最新の約定に更新"],
  signal: ["信号时刻", "Signal time", "シグナル時刻"],
  net: ["价格 × 数量", "Price × size", "価格 × 数量"],
  loadingFailed: ["无法核对该策略的成交流水。", "Could not verify this strategy’s fill history.", "この戦略の約定履歴を確認できません。"],
} as const;

export const strategyPlatformJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const platformText = (t: Translate) => (key: keyof typeof messages) => t(messages[key][0], messages[key][1]);
