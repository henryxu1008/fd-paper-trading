import type { Translate } from "../language";

const labels = {
  select: ["切换交易账户", "Switch trading account", "取引口座の切替"],
  reset: ["切换账户会清除当前委托草稿。", "Switching accounts clears the order draft.", "口座を切り替えると注文の下書きが消去されます。"],
  paper: ["本机练习账户", "Paper account", "ローカル練習口座"],
  demo: ["交易所测试账户", "Exchange test trading", "取引所デモ"],
  live: ["实盘账户", "Live account", "実取引口座"],
  snapshot: ["本机快照", "Local snapshot", "ローカル記録"],
  warning: ["图表和盘口仅供参考。请在原账户页重新核价、预览并确认委托。", "Chart and book are indicative. Check prices, preview and confirm on the account page.", "チャートと板は参考情報です。口座ページで価格と注文内容を確認してください。"],
  orders: ["查看该品种订单", "View orders for this market", "この銘柄の注文"],
  ticket: ["打开账户委托页", "Open account ticket", "口座の注文画面へ"],
  manage: ["管理账户", "Manage account", "口座管理"],
  missing: ["账户数据不可用或已变更，请重新选择。", "Account unavailable or changed. Select again.", "口座が利用できないか変更されました。再度選択してください。"],
  unsupported: ["此账户未开放当前品种或交易类型。", "Market or product unavailable for this account.", "この口座は現在の銘柄または取引種別に対応していません。"],
  free: ["可用余额", "Available balance", "利用可能残高"],
  exposure: ["当前持仓", "Open position", "建玉"],
  pending: ["未结委托", "Outstanding orders", "未決済注文"],
  records: ["该平台测试账户未结记录", "Open records for this demo venue", "この取引所デモの未決済記録"],
  loading: ["正在读取账户…", "Loading accounts…", "口座を読み込み中…"],
  retry: ["重新读取", "Reload", "再読み込み"],
} as const;
export const tradingAccountsJa = Object.fromEntries(Object.values(labels).map(([zh, , ja]) => [zh, ja]));
export const accountText = (t: Translate) => (key: keyof typeof labels) => t(labels[key][0], labels[key][1]);
