import type { Translate } from "../language";

const messages = {
  trend_period: ["短线走势仅支持最近 20 分钟，其他区间请在行情图核对。", "Short-term analysis covers the latest 20 minutes. Check the chart for other periods.", "短期分析の対象は直近20分です。他の期間はチャートでご確認ください。"],
  trend: ["近 20 分钟走势", "20-minute trend", "直近20分の動き"],
  rising: ["收盘价上涨，短均线在长均线上方。", "Closes rose and the short average is above the long one.", "終値が上昇し、短期平均が長期平均を上回っています。"],
  falling: ["收盘价下跌，短均线在长均线下方。", "Closes fell and the short average is below the long one.", "終値が下落し、短期平均が長期平均を下回っています。"],
  mixed: ["区间涨跌和两条均线没有给出一致方向。", "The return and moving averages show no common direction.", "騰落率と移動平均線の方向が一致していません。"],
  flat: ["收盘价没有变化，无法判断动量。", "Closes were flat. Momentum is indeterminate.", "終値に変化がなく、勢いは判断できません。"],
  closes: ["核对 21 个一分钟收盘价", "Check 21 one-minute closes", "1分足の終値21本を確認"],
  method: ["仅使用连续收盘价。均线和 RSI 均在此窗口内计算，不预测后续走势。", "Averages and RSI use only these consecutive closes. These figures describe past prices.", "この期間の連続した終値だけで平均とRSIを計算します。将来の予測ではありません。"],
  noTrend: ["缺少最近连续 21 根已收盘的一分钟 K 线，无法解读短线走势。", "Short-term trend unavailable. The last 21 complete, consecutive one-minute bars are required.", "直近の確定した1分足が21本連続していないため、短期の動きは判断できません。"],
  exposure: ["持仓集中度", "Exposure by instrument", "保有集中度"],
  gross: ["总名义敞口", "Gross notional", "想定元本の合計"],
  stress: ["核对组合压力测试", "Inspect portfolio stress test", "ポートフォリオのストレステストを確認"],
  weighting: ["按名义敞口占比排序。多空不抵消，期权计入标的名义价值。情景列显示各品种对权益的影响。", "Shares use gross notional, with no offset for shorts. Options count at underlying notional. Scenarios show each instrument’s impact on equity.", "売りと買いを相殺せず、オプションは原資産の想定元本で計上します。シナリオ別に純資産への影響を示します。"],
  noExposure: ["名义敞口为零，或部分持仓缺少当前可用的报价，无法计算集中度。", "Concentration unavailable. Gross exposure is zero or a current quote is missing.", "想定元本がゼロ、または現在の価格が不足しているため集中度は算出できません。"],
  attribution: ["分品种损益", "P&L by instrument", "銘柄別損益"],
  noAttribution: ["没有可按品种核对的平仓结果，无法拆解净损益。", "There are no verifiable closes by instrument for a net P&L breakdown.", "銘柄別に確認できる決済がないため、純損益を分解できません。"],
  net: ["已实现净损益从低到高排列。手续费涵盖本期全部成交，无需从净损益中再扣一次。横线表示未平仓或记录不全。", "Realized net P&L runs lowest to highest. Fees cover all fills in the period. Do not subtract them again. A dash means no closes or incomplete data.", "実現純損益の昇順です。手数料は期間中の全約定分で、再控除は不要です。未決済や記録不足は横線で示します。"],
  receiptGap: ["运行批次或成交归属不完整，无法核对本批次的成交汇总。", "Release or fill attribution is incomplete. Release totals cannot be verified.", "リリースまたは約定の記録が不十分なため、このリリースの集計は確認できません。"],
  noClose: ["本批次尚无平仓，无法评估已实现收益。", "This release has no closes yet to assess realized returns.", "このリリースには決済がなく、実現損益を評価できません。"],
  fewCloses: ["本批次平仓少于 5 次，样本不足以判断策略表现。", "Fewer than five closes in this release. Too little evidence to assess strategy performance.", "このリリースの決済は5回未満のため、戦略の評価には不十分です。"],
} as const;

export const assistantResearchJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const researchText = (t: Translate) => (key: keyof typeof messages) => t(messages[key][0], messages[key][1]);
