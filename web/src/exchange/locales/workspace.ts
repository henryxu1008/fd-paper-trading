import type { Translate } from "../language";

const labels = {
  title: ["工作区", "Workspaces", "ワークスペース"],
  name: ["工作区名称", "Workspace name", "ワークスペース名"],
  add: ["保存工作区", "Save workspace", "ワークスペースを保存"],
  update: ["更新工作区", "Update workspace", "ワークスペースを更新"],
  restore: ["恢复工作区", "Restore workspace", "ワークスペースを復元"],
  remove: ["删除工作区", "Delete workspace", "ワークスペースを削除"],
  scope: ["保存当前品种、交易类型、周期和布局。恢复时清空草稿，账户和委托信息不保存。", "Save the market, product, interval and layout. Restoring clears drafts. Accounts and orders are excluded.", "銘柄、取引種別、時間足、配置を保存します。復元時に下書きは消去され、口座と注文情報は保存されません。"],
  storage: ["本机存储不可用，当前更改未保存。", "Storage is unavailable. Changes are unsaved.", "ストレージを利用できません。変更は保存されていません。"],
  full: ["最多保存 8 个工作区。可填写已有名称进行更新。", "Up to 8 workspaces. Enter an existing name to update it.", "8 件まで保存可能です。既存の名前を入力すると更新できます。"],
  gone: ["该品种暂不可用", "Market currently unavailable", "銘柄は現在利用できません"],
  pick: ["图上触发价", "Chart stop price", "チャートでトリガー価格を選択"],
  choose: ["点选价格作为条件单触发价，之后在交易面板预览。", "Pick a trigger price, then preview the stop order in the ticket.", "トリガー価格を選び、注文パネルで条件注文を確認します。"],
  bid: ["买一填限价", "Use best bid as limit", "最良買気配を指値に入力"],
  ask: ["卖一填限价", "Use best ask as limit", "最良売気配を指値に入力"],
  preview: ["预览当前模拟订单", "Preview paper order", "模擬注文をプレビュー"],
  hint: ["图表或快捷键生成的草稿需先预览，再确认提交。", "Review chart and shortcut drafts before confirming.", "チャートやショートカットで作成した下書きはプレビュー後に確定してください。"],
} as const;

export const workspaceJa = Object.fromEntries(Object.values(labels).map(([zh, , ja]) => [zh, ja]));
export const workspaceText = (t: Translate) => (key: keyof typeof labels) => t(labels[key][0], labels[key][1]);
