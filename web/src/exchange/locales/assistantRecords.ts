import type { Translate } from "../language";

const details = {
  liquidated: ["订单涉及强平", "Liquidation recorded", "強制決済を記録"],
  partial: ["只成交了部分委托量", "Only part of the order filled", "一部のみ約定しました"],
  adverse: ["不利滑点达到 10 基点", "Adverse slippage reached 10 bp", "不利なスリッページが10bp以上です"],
  missing_price: ["成交缺少可比基准价", "No comparable fill benchmark", "約定の比較基準価格なし"],
  pending: ["仍在等待成交", "Waiting for a fill", "約定待ち"],
  cancelled: ["已撤销委托", "Order cancelled", "注文取消済み"],
  settled: ["已记录成交", "Fill recorded", "約定を記録"],
  gain: ["当日净盈利", "Net gain", "当日純利益"],
  loss: ["当日净亏损", "Net loss", "当日純損失"],
  even: ["当日盈亏持平", "Break-even", "当日損益ゼロ"],
  open: ["当日有成交，尚无平仓", "Fills but no closes that day", "当日は約定のみ、決済なし"],
  no_evidence: ["当前版本没有可核对的决策记录", "No decision evidence for this version", "このバージョンの判断記録がありません"],
  RUNNING: ["运行中", "Running", "稼働中"],
  STOPPED: ["已结束", "Stopped", "終了"],
  PAUSED: ["已暂停", "Paused", "一時停止中"],
  SELLING: ["卖出中", "Selling", "売却中"],
  EXITING: ["结算中", "Exiting", "決済中"],
  sma_cross: ["快线上穿慢线时产生买入信号，下穿时产生卖出信号。", "A cross above the slow average signals a buy. A cross below signals a sell.", "短期線が長期線を上抜くと買い、下抜くと売りのシグナルが出ます。"],
  macd_cross: ["MACD 线上穿信号线时产生买入信号，下穿时产生卖出信号。", "MACD crossing above its signal line signals a buy. Crossing below signals a sell.", "MACD がシグナル線を上抜くと買い、下抜くと売りのシグナルが出ます。"],
  rsi_reversion: ["RSI 低于超卖阈值时产生买入信号，高于超买阈值时产生卖出信号。", "RSI below the oversold level signals a buy. Above the overbought level it signals a sell.", "RSI が売られすぎ水準を下回ると買い、買われすぎ水準を超えると売りのシグナルが出ます。"],
  bollinger_breakout: ["收盘价高于布林带上轨时产生买入信号，低于中轨时产生卖出信号。", "A close above the upper band signals a buy. A close below the middle band signals a sell.", "終値が上限バンドを超えると買い、中央線を下回ると売りのシグナルが出ます。"],
  dca: ["按 UTC 对齐的 K 线间隔定期产生买入信号，模板本身没有卖出信号。", "The template schedules buys at UTC-aligned bar intervals. It has no sell signal.", "UTC 基準で指定の足数ごとに買いシグナルが出ます。売りシグナルはありません。"],
  avg: ["成交均价", "Average fill price", "平均約定価格"],
  truncatedOrders: ["列出 5 笔订单，统计最多覆盖最近 30 笔。", "Showing 5 orders. Statistics cover up to 30 recent orders.", "5件を表示し、直近最大30件の注文を集計しています。"],
  truncatedPlans: ["列出 5 个策略，优先展示尚未结束的策略。", "Showing 5 strategies, with active plans first.", "未終了の戦略を優先して5件表示します。"],
  truncatedDays: ["只列出最近 5 个成交日，汇总覆盖整个查询区间。", "Showing the latest 5 days with fills. Totals cover the entire period.", "直近5約定日を表示し、全期間を集計しています。"],
  dates: ["复盘页按 UTC 整日显示，核对时请留意报告的截止时刻。", "The review page covers full UTC days. Check the report cutoff time when comparing.", "振り返りは UTC の日単位です。比較時はレポートの締め時刻をご確認ください。"],
} as const;

export const assistantRecordsJa = Object.fromEntries(Object.values(details).map(([zh, , ja]) => [zh, ja]));
export const recordText = (t: Translate) => (key: string) => {
  if (!Object.hasOwn(details, key)) return "—";
  const [zh, en] = details[key as keyof typeof details];
  return t(zh, en);
};
