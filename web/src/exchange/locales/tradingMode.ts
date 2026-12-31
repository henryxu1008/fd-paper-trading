import type { Translate } from "../language";

const labels = {
  label: ["交易模式", "Trading mode", "取引モード"],
  demo: ["模拟交易", "Demo trading", "デモ取引"],
  real: ["真实交易", "Live trading", "実取引"],
  unavailable: ["未开通", "Unavailable", "未開通"],
  scope: ["订单仅在站内撮合，账户余额不可提现。", "Orders are matched on this site. Account balances cannot be withdrawn.", "注文はサイト内でのみ約定し、口座残高は出金できません。"],
} as const;

export const tradingModeJa = Object.fromEntries(Object.values(labels).map(([zh, , ja]) => [zh, ja]));
export const modeText = (t: Translate) => (key: keyof typeof labels) => t(labels[key][0], labels[key][1]);
