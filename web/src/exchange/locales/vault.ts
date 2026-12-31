import type { Translate } from "../language";

const messages = {
  title: ["本机凭据", "Local credentials", "ローカル認証情報"],
  wizard: ["连接向导", "Connection wizard", "接続ウィザード"],
  system: ["系统凭据库", "System keyring", "システムキーリング"],
  environment: ["环境变量", "Environment variables", "環境変数"],
  ready: ["已读取", "Loaded", "読み込み済み"],
  missing: ["未找到凭据", "Credentials missing", "認証情報なし"],
  expired: ["本机期限已过", "Expired locally", "ローカル期限切れ"],
  unavailable: ["请检查并解锁系统凭据库", "Check and unlock your keyring", "キーリングを確認してロックを解除してください"],
  loading: ["等待凭据库刷新", "Waiting for keyring refresh", "キーリングの更新待ち"],
  invalid: ["凭据无效或重复", "Invalid or duplicate credentials", "無効または重複した認証情報"],
  revoked: ["本机已撤销", "Revoked locally", "ローカルで取り消し済み"],
  created: ["首次配置", "Added", "新規設定"],
  rotated: ["整组轮换", "Set rotated", "一括更新"],
  demo: ["测试账户密钥", "Demo key", "デモキー"],
  read: ["只读密钥", "Read key", "読み取りキー"],
  both: ["只读和交易密钥", "Read and trading keys", "読み取り・取引キー"],
  until: ["本机到期时间", "Local expiry", "ローカル有効期限"],
  warning: ["七日内到期", "Expires within 7 days", "7日以内に期限切れ"],
  history: ["最近变更记录", "Recent changes", "最近の変更"],
  local: ["状态仅表示本机读取结果。交易所权限需单独核验。", "This status covers local access. Verify exchange permissions separately.", "ここではローカルの読み取り状態を示します。取引所の権限は別途確認してください。"],
  steps: ["在项目根目录的 PowerShell 中运行向导，添加、轮换或撤销凭据。密钥只在本机终端隐藏输入。", "Run the wizard from PowerShell in the project directory to add, rotate or revoke keys. Use the hidden prompts on this computer.", "プロジェクト直下の PowerShell で追加・更新・取り消しを行います。キーはこの端末の非表示プロンプトでのみ入力します。"],
  start: ["首次启用时，停止旧实例后用以下命令启动。系统凭据库模式会忽略环境变量中的账户。", "To switch, stop the previous instance and start with this command. Keyring mode ignores environment accounts.", "切り替え時は以前のインスタンスを停止し、次のコマンドで起動してください。キーリング使用時は環境変数の口座を無視します。"],
  caution: ["请先核对未结订单。撤销只在本机生效，交易所仍保留原密钥和订单。", "Check open orders first. Local revocation leaves keys and orders at the exchange intact.", "未完了注文を先に確認してください。ローカルで取り消しても取引所のキーと注文は残ります。"],
  practice: ["当前练习实例只支持测试账户密钥。外部账户需要独立的公开行情实例。", "Practice instances accept demo keys only. External accounts require a separate public quotes instance.", "練習環境はデモキー専用です。外部口座には別の公開相場環境が必要です。"],
  enable: ["启动命令默认关闭测试账户新单。要单独允许新单，启动时需加", "New demo orders are off by default. To allow them explicitly, add", "デモの新規注文は初期状態では無効です。許可するには起動時に追加してください"],
} as const;

export const vaultJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const vaultText = (t: Translate) => (key: keyof typeof messages) => t(messages[key][0], messages[key][1]);
