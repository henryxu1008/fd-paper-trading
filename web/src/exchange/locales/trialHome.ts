import type { Translate } from "../language";

const messages = {
  brand: ["FD Paper · 邀请体验", "FD Paper · Private trial", "FD Paper · 招待制トライアル"],
  publicBrand: ["FD Paper · 模拟交易", "FD Paper · Paper trading", "FD Paper · 模擬取引"],
  recovery: ["前往安全中心保存恢复码", "Save a recovery code in Security", "セキュリティ画面で復旧コードを保存"],
  welcome: ["从第一笔模拟交易开始", "Place your first practice order", "初めての模擬取引を体験"],
  description: ["用合成行情练习下单、查单和撤单。练习金没有现金价值，无需充值。", "Learn to place, check and cancel orders with synthetic prices. Practice funds have no cash value. No deposit needed.", "合成相場で発注、注文照会、取消を練習できます。練習資金は換金できず、入金も不要です。"],
  start: ["核对钱包里的练习金", "Check your practice funds", "ウォレットで練習資金を確認"],
  beforeFunding: ["首次打开钱包时，系统会自动记入初始练习金。刷新页面或再次登录都不会重复发放。", "Your wallet receives its starting credit when it first opens. Reloading or signing in again never issues another credit.", "ウォレットを初めて開くと練習資金が付与されます。再読み込みや再ログインで重複して付与されることはありません。"],
  funded: ["初始练习金已到账", "Your practice funds are ready", "練習資金が付与されました"],
  orderGuide: ["打开 BTC/USDT 快捷交易，输入模拟金额，核对价格和手续费后再提交。", "Open BTC/USDT Quick trade, enter a practice amount and review the price and fees before submitting.", "BTC/USDT のクイック取引で練習金額を入力し、価格と手数料を確認してから注文します。"],
  first: ["首笔模拟委托已提交", "Your first practice order was placed", "初めての模擬注文を受け付けました"],
  receipt: ["提交后可能还在等待成交。打开订单记录，核对委托状态、成交数量和手续费。", "Your order may still be pending. Check the status, filled quantity and fees in your order history.", "約定待ちの場合もあります。注文履歴でステータス、約定数量、手数料をご確認ください。"],
  current: ["当前可用练习金", "Available practice funds", "現在利用できる練習資金"],
  progress: ["试用进度", "Trial progress", "体験の進捗"],
  credit: ["练习金到账", "Practice funds credited", "練習資金の付与"],
  submitted: ["提交首笔模拟委托", "Place a practice order", "初回の模擬注文"],
  funding: ["练习金如何使用？", "How do practice funds work?", "練習資金の使い方"],
  explain: ["首次打开钱包自动记入 {grant}。仅供模拟交易，不能提现。重复登录不会追加练习金，挂单会暂时冻结对应金额。", "Your wallet receives {grant} when it first opens. This credit is for practice only and cannot be withdrawn. Signing in again does not add funds. Pending orders reserve part of your balance.", "ウォレットを初めて開くと {grant} が付与されます。模擬取引専用で出金はできません。再ログインしても増額されず、未約定の注文に必要な金額は一時的に拘束されます。"],
  trade: ["试试快捷交易", "Try Quick trade", "クイック取引を試す"],
  history: ["查看订单记录", "View order history", "注文履歴を見る"],
  feedback: ["反馈试用体验", "Share feedback", "フィードバックを送る"],
  failed: ["暂时无法确认试用进度", "Trial progress is unavailable", "体験の進捗を確認できません"],
  network: ["安装后仍需连接试用服务才能查看行情和交易。", "You still need a connection to the trial service for quotes and trading.", "インストール後も、相場の確認と取引には試用サービスへの接続が必要です。"],
} as const;

export const trialHomeJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const trialHomeText = (t: Translate) => (key: keyof typeof messages) => {
  const [zh, en] = messages[key];
  return t(zh, en);
};
