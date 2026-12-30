import type { Translate } from "../language";

const messages = {
  title: ["数据与隐私", "Data and privacy", "データとプライバシー"],
  retention: [
    "以下数据保留 {days} 天后自动清理。未使用的邀请从过期或撤销时起算，重置凭据从使用或失效时起算，工单正文从工单关闭时起算。",
    "Unused invitations, reset codes and support ticket text are cleared after {days} days. The clock starts when an invitation expires or is revoked, a code is used or expires, or a ticket is closed.",
    "未使用の招待は期限切れまたは取り消し後、再設定用コードは使用または失効後、お問い合わせの本文は対応終了後、{days}日で自動整理されます。",
  ],
  export: ["导出我的数据", "Export my data", "自分のデータを出力"],
  exported: ["已导出个人数据", "Personal data exported", "個人データを出力しました"],
  closed: ["已注销账户", "Account closed", "アカウントを削除しました"],
  contents: [
    "包含个人资料、偏好、模拟交易和账务、自己的社区内容及工单对话。不含凭据和内部备注。",
    "Includes your profile, preferences, virtual trades and accounting, your community content and support conversations. Credentials and internal notes are excluded.",
    "プロフィール、設定、模擬取引と会計、自分の投稿とサポートの会話が含まれます。認証情報と内部メモは含みません。",
  ],
  download: ["下载 JSON 文件", "Download JSON file", "JSON ファイルをダウンロード"],
  sensitive: [
    "文件含个人资料和模拟交易记录。请保存在私人设备上，不要转发。",
    "The file contains personal details and paper trading records. Save it on a private device and keep it to yourself.",
    "個人情報と模擬取引の記録が含まれます。個人の端末に保管し、共有しないでください。",
  ],
  ready: ["已请求下载，请检查浏览器的下载记录。", "Download requested. Check your browser’s downloads.", "ブラウザーのダウンロード履歴をご確認ください。"],
  close: ["注销试用账户", "Close trial account", "お試しアカウントを削除"],
  impact: [
    "注销后立即退出所有设备，放弃剩余模拟资产并释放试用名额。账户无法恢复，再次注册会从新账户开始。",
    "Closing signs you out everywhere, forfeits remaining virtual assets and frees your trial seat. Closure is permanent. Registering again creates a fresh account.",
    "全端末からログアウトし、残りの仮想資産とお試し枠を失います。アカウントは復元できません。再登録すると新しいアカウントが作成されます。",
  ],
  removal: [
    "注销时立即对邮箱、工单和社区内容脱敏，删除登录凭据及个人偏好。",
    "Closure immediately masks email, support tickets and community content, and deletes sign-in credentials and preferences.",
    "削除時にメールアドレス、お問い合わせとコミュニティの内容をマスキングし、認証情報と個人設定を削除します。",
  ],
  kept: [
    "去标识的账务、订单、必要审计和统计记录会保留。在线清理不删除备份或已下载的副本。",
    "De-identified accounting, order, required audit and statistical records are retained. Online cleanup leaves backups and downloaded copies intact.",
    "個人を特定する情報を除いた会計、注文、必要な監査と集計の記録は保持します。バックアップとダウンロード済みのファイルは削除されません。",
  ],
  before: ["注销前请先导出需要保留的数据。", "Export any data you need before closing.", "必要なデータを事前にダウンロードしてください。"],
  continue: ["继续验证身份", "Continue to verification", "本人確認に進む"],
  confirm: ["确认永久注销", "Permanently close account", "削除を確定"],
  email: ["重新输入账户邮箱", "Re-enter your account email", "メールアドレスを再入力"],
  done: ["试用账户已注销，所有设备已退出。", "Trial account closed. All sessions signed out.", "お試しアカウントを削除し、全端末からログアウトしました。"],
  uncertain: [
    "暂时无法确认注销结果，请先刷新账户状态或联系管理员。",
    "Closure could not be confirmed. Refresh your account status or contact the administrator.",
    "削除結果を確認できません。状態を更新するか、管理者にお問い合わせください。",
  ],
  blocked: ["注销前还需处理", "Before closing", "削除前に必要な操作"],
  staff: [
    "请联系管理员解除后台角色。管理员需先移交权限。",
    "Ask an administrator to remove your staff role. Administrators must transfer their privileges first.",
    "管理者に権限の解除をご依頼ください。管理者は先に権限を移譲してください。",
  ],
  orders: ["撤销挂单并结清合约或期权持仓。", "Cancel open orders and settle futures or options.", "未約定注文の取り消しと先物・オプションの決済が必要です。"],
  plans: ["停止未结束的跟单、策略或机器人。", "Stop any active copy plans, strategies or bots.", "コピー取引、戦略、ボットを停止してください。"],
  other: ["请联系管理员核对账户状态。", "Contact an administrator about your account status.", "管理者に状態をご確認ください。"],
  invite: ["此账户没有已验证的试用邀请，请联系管理员。", "This account has no verified trial invitation. Contact an administrator.", "確認済みの招待がありません。管理者にお問い合わせください。"],
  refresh: ["刷新注销条件", "Refresh closure requirements", "削除条件を更新"],
  privacy_blocked: ["账户状态已变化，请重新核对注销条件。", "Account status changed. Review the closure requirements again.", "状態が変わりました。削除条件を再確認してください。"],
  privacy_email_mismatch: ["请输入当前账户的邮箱。", "Enter the email for this account.", "現在のアカウントのメールアドレスを入力してください。"],
} as const;

export function privacyLabel(key: keyof typeof messages): [string, string] {
  const [zh, en] = messages[key];
  return [zh, en];
}
export const privacyJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const privacyText = (t: Translate) => (key: keyof typeof messages) => t(...privacyLabel(key));
