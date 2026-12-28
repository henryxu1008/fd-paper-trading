import type { Translate } from "../language";

const messages = {
  overview: ["经营概览", "Overview", "運営概要"],
  customers: ["用户行为", "User activity", "ユーザー行動"],
  execution: ["委托与策略", "Orders and strategies", "注文と戦略"],
  active: ["主动参与账户", "Active accounts", "アクティブ口座"],
  logins: ["登录账户", "Accounts signed in", "ログイン口座"],
  orders: ["受理委托", "Orders accepted", "受理注文"],
  filled_orders: ["有成交的委托", "Orders with fills", "約定のある注文"],
  strategy_users: ["启用策略的账户", "Strategy users", "戦略利用口座"],
  strategy_starts: ["策略启动次数", "Strategies started", "戦略開始回数"],
  first_traders: ["首次成交账户", "First-time traders", "初回約定口座"],
  returning_traders: ["再次成交账户", "Returning traders", "再取引口座"],
  behaviorRule: ["主动参与包括登录、自主委托、启动个人策略或报名活动。曾在统计期之前成交的账户再次成交时，计入再次成交账户。每日和整段分别去重。", "Activity counts sign-ins, manual orders, personal strategy starts and event entries. Returning traders also filled before the period. Each day and the whole period are deduplicated separately.", "ログイン、自主注文、個人戦略の開始またはイベント参加を集計。期間前にも約定があれば再取引です。日別と期間全体で個別に重複を除きます。"],
  orderRule: ["按自主委托的受理日统计。截至报表时点有至少一笔成交即计入，部分成交和子单归回原委托。", "Orders count on the day accepted. Any fill by the cutoff counts, including partial and child fills on the original order.", "自主注文の受理日で集計。締め時点までの部分約定や子注文の約定も元注文に含めます。"],
  evidence: ["成交来源核对", "Reconcile fills", "約定内訳の照合"],
  kind: ["账本事件", "Ledger event", "台帳イベント"],
  whole: ["统计期合计", "Whole period", "期間合計"],
  scope: ["核对日期", "Reconciliation date", "照合日"],
  matched: ["笔数和费用合计一致", "Fill count and fees match", "約定数と手数料の合計が一致"],
  mismatch: ["汇总与明细不符，请刷新核对。", "Totals and details differ. Refresh to check again.", "集計と明細が一致しません。更新して再確認してください。"],
  feeGap: ["缺失手续费的成交笔数", "Fills with unknown fees", "手数料不明の約定数"],
  feeNote: ["手续费仅合计有记录的金额。", "Only recorded fees are included.", "手数料は記録された分のみ集計します。"],
  dedupe: ["同一账户可能有多类成交，各行账户数不能相加。", "Accounts may appear in several rows. Do not add the account counts.", "同じ口座が複数行に含まれるため口座数は合算できません。"],
  snapshot: ["报表快照", "Report snapshot", "レポートのスナップショット"],
  changed: ["报表记录已变化，请刷新核对后再导出。", "The report changed. Refresh and review it before exporting.", "レポートが変更されました。更新して確認後に再出力してください。"],
  incident_acknowledge: ["确认告警", "Acknowledge alert", "アラート確認"],
  incident_handle: ["记录处置", "Record response", "対応を記録"],
  incident_verify: ["核验恢复", "Verify recovery", "復旧確認"],
  capacity_export: ["导出容量记录", "Export capacity observation", "負荷記録の出力"],
  metrics_export: ["导出运行指标", "Export service metrics", "稼働指標の出力"],
  incidents: ["异常处置", "Incident response", "障害対応"],
  idle: ["没有待处理的异常", "No incidents pending", "未対応の障害はありません"],
  open: ["待确认", "New", "未確認"],
  acknowledged: ["已确认", "Acknowledged", "確認済み"],
  handled: ["待核验", "Awaiting verification", "検証待ち"],
  alert: ["告警中", "Alert active", "アラート発生中"],
  waiting: ["缺少有效观测", "Observation unavailable", "有効な観測なし"],
  clear: ["告警已消失", "Alert cleared", "アラート解消"],
  review: ["告警已更新，请关闭并重新核对。", "This alert changed. Close and review again.", "アラートが更新されました。閉じて再確認してください。"],
  note: ["操作会写入审计记录。处置记录不会改变运行状态，监控确认恢复后才可关闭。", "Actions are audited. Recording a response leaves monitoring unchanged. Closure requires observed recovery.", "操作は監査に記録されます。対応の記録は稼働状態を変更しません。復旧の観測後に完了できます。"],
  quality: ["服务质量", "Service quality", "サービス品質"],
  scopeNote: ["只统计本进程近期完成的业务 HTTP 请求。排除后台、管理端和子任务。", "Recent completed application HTTP requests in this process only. Excludes background work, admin routes and child spans.", "このプロセスで完了した直近の業務 HTTP リクエストのみ。バックグラウンド、管理画面、子処理は除外します。"],
  trim: ["更早的链路记录已移出采样窗口。", "Earlier traces have left this sample.", "古いトレースは集計範囲外です。"],
  sample: ["样本请求", "Sampled requests", "集計リクエスト"],
  p95: ["P95 延迟", "P95 latency", "P95 遅延"],
  detail: ["核对请求样本", "Inspect requests", "リクエストを確認"],
  omitted: ["暂无可核对的请求样本", "No requests available for review", "確認可能なリクエストがありません"],
} as const;

export function serviceDeskLabel(key: keyof typeof messages): [string, string] {
  const [zh, en] = messages[key];
  return [zh, en];
}

export const serviceDeskJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const serviceDeskText = (t: Translate) => (key: keyof typeof messages) => t(messages[key][0], messages[key][1]);
