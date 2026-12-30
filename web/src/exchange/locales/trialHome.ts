import type { Translate } from "../language";

const messages = {
  brand: ["FD Paper · 邀请体验", "FD Paper · Private trial", "FD Paper · 招待制トライアル"],
  publicBrand: ["FD Paper · 模拟交易", "FD Paper · Paper trading", "FD Paper · 模擬取引"],
  recovery: ["前往安全中心保存恢复码", "Save a recovery code in Security", "セキュリティ画面で復旧コードを保存"],
  welcome: ["从第一笔模拟交易开始", "Place your first practice order", "初めての模擬取引を体験"],
  description: ["练习下单、查单和撤单。练习金没有现金价值，无需充值。", "Learn to place, check and cancel orders. Practice funds have no cash value. No deposit needed.", "発注、注文照会、取消を練習できます。練習資金は換金できず、入金も不要です。"],
  quotesIntro: ["用公开市场行情练习下单、查单和撤单。练习金没有现金价值，无需充值。", "Practice placing, checking and cancelling orders with public market prices. Practice funds have no cash value. No deposit needed.", "公開相場で発注、注文照会、取消を練習できます。練習資金は換金できず、入金も不要です。"],
  sources: ["公开行情", "Public quotes", "公開相場"],
  perp: ["永续参考", "Perp ref.", "無期限参考"],
  contract: ["股票和商品采用 Hyperliquid xyz 永续合约参考价，与标的本身的价格可能不同。交易时段按标的市场日历执行。", "Stocks and commodities use Hyperliquid xyz perpetual contract prices. They may differ from underlying prices. Trading follows the underlying market’s calendar.", "株式と商品には Hyperliquid xyz の無期限契約の参考価格を使用します。原資産の価格とは異なる場合があります。取引時間は原資産の市場に従います。"],
  feedHint: ["股票、商品和外汇为合约参考价", "Stocks, commodities and FX use contract reference prices", "株式・商品・為替は契約の参考価格"],
  fx: ["合约标记价", "Contract mark", "契約マーク価格"],
  midpoint: ["永续盘口中间价", "Perpetual midpoint", "無期限契約の板の仲値"],
  latestBar: ["最新 K 线收盘价", "Latest candle close", "直近ローソク足の終値"],
  candleLag: ["K 线约每 30 秒更新，可能滞后于报价。", "Candles refresh about every 30 seconds and may lag quotes.", "ローソク足は約30秒ごとに更新され、気配値より遅れる場合があります。"],
  feedData: ["显示最近一次公开报价，缺失数据以横线表示。", "The latest public quote is shown. Dashes indicate missing data.", "直近の公開価格を表示します。欠損した項目は横線で示します。"],
  license: ["仅供非商业模拟学习。Binance 行情经采样和格式处理，未经 Binance 背书。衍生行情数据适用", "For non-commercial practice only. Binance data is sampled and reformatted. No endorsement by Binance. Derived Binance data is licensed under", "非商用の練習専用です。Binance のデータは抽出・整形済みで、同社の推奨を受けていません。派生相場データのライセンスは"],
  markets: ["各品种按各自交易时段提供公开报价，所有委托仅使用练习金进行模拟撮合。无可用报价的品种暂停下单。", "Markets use public prices during their respective sessions. All orders are simulated with practice funds. Orders pause for markets without a usable quote.", "各銘柄の取引時間内に公開価格を表示し、練習資金で模擬約定します。有効な価格がない銘柄は発注を停止します。"],
  pricing: ["报价来源和时间按品种标注。模拟盘口用于估算成交，不代表真实市场深度。等待报价、报价异常或过期时，暂停该品种下单和撮合，已有挂单仍可撤销。系统不会用合成价格替代缺失的公开报价。", "Each market shows its provider and quote time. Simulated depth is for fill estimates only. Missing, anomalous or stale quotes pause new orders and fills for that market. Open orders can still be cancelled. Missing prices are never replaced by synthetic ones.", "銘柄ごとに配信元と時刻を表示します。模擬板は約定見積用です。欠損、異常、遅延時は対象銘柄の発注と約定を停止します。注文の取消は可能です。欠損した公開価格を合成価格で補うことはありません。"],
  paused: ["暂停下单和撮合，可撤单", "Orders and fills paused. You can cancel open orders.", "発注と約定を停止中です。注文の取消は可能です。"],
  book: ["模拟盘口", "Simulated depth", "模擬板"],
  reference: ["外汇采用 gTrade 合约标记价，盘口和买卖价为模拟值，不能用于银行换汇。", "FX uses gTrade contract marks with simulated depth and bid/ask. Bank conversion rates may differ.", "為替は gTrade の契約マーク価格を使用します。板と気配値は模擬値です。銀行の換算レートとは異なる場合があります。"],
  noBars: ["暂无公开 K 线数据", "No public candles available", "公開ローソク足データはありません"],
  stats: ["有 24 小时涨跌数据的交易对", "Pairs with 24h changes", "24時間騰落率のある銘柄"],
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
