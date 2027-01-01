import type { Translate } from "../language";

const labels = {
  countdown: ["到期倒计时", "Time to expiry", "満期まで"],
  entry: ["入场价", "Entry", "開始価格"],
  close: ["结算价", "Close", "決済価格"],
  returned: ["实际返还", "Payout", "受取額"],
  results: ["近期结算 · 净盈亏", "Recent results · Net P&L", "直近の決済・純損益"],
  settling: ["等待结算", "Settling", "決済待ち"],
  demo: ["模拟资金", "Demo funds", "デモ資金"],
  title: ["到期期权", "Fixed-expiry options", "満期固定オプション"],
  expiry: ["结算期", "Settlement period", "決済期間"],
  stake: ["下单金额（USDT）", "Order amount (USDT)", "注文額（USDT）"],
  allocation: ["使用可用余额的比例", "Share of available balance", "利用可能残高に対する割合"],
  reference: ["入场参考价", "Entry reference", "開始時の基準価格"],
  profit: ["盈利比例", "Profit rate", "利益率"],
  estimated: ["预计盈利", "Potential profit", "利益の見込み"],
  waiting: ["等待有效报价结算", "Waiting for a valid settlement quote", "有効な決済価格を待っています"],
  unavailable: ["该结算期尚未开放", "This settlement period is unavailable", "この決済期間は利用できません"],
  invalidStake: ["请输入至少 1 USDT，最多两位小数。", "Enter at least 1 USDT with up to 2 decimal places.", "1 USDT以上、小数点以下2桁以内で入力してください。"],
  mode: ["订单仅在站内结算，余额不可提现。", "Orders settle on this site. Balances cannot be withdrawn.", "注文はサイト内で決済され、残高の出金はできません。"],
  terms: ["方向正确返还下单金额并计入盈利，方向错误扣除下单金额，价格持平全额退回。", "A correct direction returns the order amount plus profit. An incorrect direction loses the order amount. A tie returns the full amount.", "方向が当たると注文額と利益が戻り、外れると注文額を失います。同値の場合は全額が戻ります。"],
  quote: ["入场价以受理时的报价为准，到期后使用首个有效报价结算。", "Entry uses the quote at acceptance. Settlement uses the first valid quote at or after expiry.", "開始価格は受付時の価格を使用し、決済は満期以降の最初の有効価格で行います。"],
  review: ["核对期权订单", "Review option order", "オプション注文を確認"],
  confirm: ["确认下单", "Confirm order", "注文を確定"],
  refresh: ["报价或盈利比例已变化，请重新核对订单。", "The quote or profit rate changed. Review the order again.", "価格または利益率が変更されました。注文を再確認してください。"],
  settings: ["期权盈利比例", "Option profit rates", "オプション利益率"],
  help: ["输入百分比（例如 15 表示 15%）。留空将停用该期限，已受理订单按原比例结算。", "Enter a percentage, e.g. 15 for 15%. Leave a period blank to disable it. Accepted orders retain their original rate.", "百分率で入力します。15は15%です。空欄の期間は停止され、受付済みの注文には元の利益率が適用されます。"],
  invalidRate: ["盈利比例须在 0.01% 至 100% 之间，最多两位小数。", "Use 0.01% to 100% with up to two decimal places.", "0.01%から100%まで、小数点以下2桁以内で入力してください。"],
  saved: ["期权盈利比例已保存。", "Option profit rates saved.", "オプション利益率を保存しました。"],
  save: ["保存", "Save", "保存"],
  changed: ["盈利比例设置已更新，请刷新后重新核对。", "Profit rates were updated. Refresh and review before retrying.", "利益率が更新されました。再読み込みして確認してください。"],
  seconds120: ["120 秒", "120 sec", "120秒"],
  seconds300: ["300 秒", "300 sec", "300秒"],
  seconds600: ["10 分钟", "10 min", "10分"],
  seconds1200: ["20 分钟", "20 min", "20分"],
  seconds1800: ["30 分钟", "30 min", "30分"],
} as const;

export const expiries = [120, 300, 600, 1200, 1800] as const;
export type Expiry = typeof expiries[number];
export const timedOptionsJa = Object.fromEntries(Object.values(labels).map(([zh, , ja]) => [zh, ja]));
export const optionText = (t: Translate) => (key: keyof typeof labels) => t(labels[key][0], labels[key][1]);
