import type { Translate } from "../language";

const words = {
  title: ["逐笔跟单", "Copy fills", "約定コピー"],
  intro: ["跟随站内用户主动公开的站内成交。每个计划单独使用练习金，关闭页面后仍按设置运行。", "Follow paper fills shared by other members. Each plan uses its own practice budget and keeps running when you leave.", "他のユーザーが公開した練習注文の約定に追従します。各プランは専用練習資金で、画面を閉じても稼働します。"],
  publish: ["公开我的站内成交", "Share my paper fills", "練習注文の約定を公開"],
  scope: ["仅公开授权后该品种和产品的自主成交，包括挂单成交和自动平仓。登录用户可查看随机代号、方向、价格和时间。跟单、策略、余额和下单数量不公开。", "Share future personal fills on this market and product, including pending orders and automatic exits. Members see a random alias, direction, price and time. Copy and strategy fills, balances and sizes stay private.", "許可後のこの銘柄・商品の個人約定だけを公開します。指値約定や自動決済も含みます。ログイン済みのユーザーにランダムな別名、方向、価格、時刻を公開し、コピーや戦略の約定、残高、数量は公開しません。"],
  scopeAck: ["我同意公开所选站内成交，允许其他登录用户逐笔跟随。", "I agree to share these paper fills for signed-in members to copy.", "選択した練習注文の約定の公開と他のログインユーザーのコピーを許可します。"],
  revoke: ["停止公开", "Stop sharing", "公開を停止"],
  revokeText: ["停止后，原频道立即关闭。跟单计划将停止开仓，并在有可用盘口时退出。已产生的练习流水会保留。", "The channel closes immediately. Copies stop opening positions and exit as liquidity allows. Existing paper receipts remain.", "公開は直ちに終了します。コピーは新規建てを停止し、板に流動性が戻り次第決済します。発行済みの練習明細は残ります。"],
  mine: ["我正在公开", "Sharing now", "公開中"],
  empty: ["当前范围还没有其他用户公开站内成交。", "No other members are sharing fills in this view.", "この範囲で約定を公開している他のユーザーはいません。"],
  all: ["全部品种", "All markets", "全銘柄"],
  details: ["查看成交与跟单", "View fills and copy", "約定の確認とコピー"],
  sampleScope: ["仅展示最近 512 条流水中符合授权范围的至多 12 笔成交。", "Up to 12 eligible fills from the latest 512 ledger entries.", "直近512件の履歴から、公開対象の約定を最大12件表示します。"],
  sample: ["最近公开成交 · UTC", "Recent shared fills · UTC", "最近の公開約定 · UTC"],
  waiting: ["等待下一笔公开成交", "Waiting for a shared fill", "次の公開約定を待機中"],
  unavailable: ["未能核对公开状态，请刷新后重试。", "Could not verify sharing status. Refresh and try again.", "公開状態を確認できません。更新して再試行してください。"],
  future: ["只跟随启用后的新成交。每笔开仓上限含手续费，成交受剩余预算和盘口限制。超过 30 秒或超出允许价差的开仓会跳过。", "Only new fills are copied. Each opening cap includes fees and is limited by cash and depth. Openings over 30 seconds old or beyond your price tolerance are skipped.", "開始後の新しい約定だけが対象です。手数料込みで資金と板に応じて約定します。30秒を過ぎた新規建てや許容価格を超えたものは見送ります。"],
  contract: ["合约按自选倍数逐仓练习，每个计划最多 8 笔持仓。按来源减仓比例平仓。触发止损、强平或撤销公开时，整个计划退出。", "Contract copies use your leverage and isolated margin for up to 8 positions. Reductions follow the source proportionally. A stop, liquidation or withdrawal of consent exits the plan.", "自分で選んだ倍率の分離証拠金で最大8件を保有できます。元の決済比率に応じて縮小し、損切り、強制決済、公開停止でプランを終了します。"],
  spot: ["卖出按跟随后记录的买入数量计算比例。止损或来源停止公开时卖出本计划持仓。", "Sales reduce inventory in proportion to tracked buys. A loss stop or consent withdrawal sells only this plan’s holdings.", "追従後に記録した買付数量に応じて売却します。損切りや公開停止ではこのプランの保有分だけを売却します。"],
  exits: ["暂停后仍会跟随减仓。退出不受开仓价差限制，深度不足时等待后续报价，损失可能超过止损比例。", "Reductions remain active while paused. Exits have no opening price cap. Thin books can delay exits and losses may exceed your stop.", "一時停止中も決済に追従します。決済には新規建て時の価格制限がなく、板が薄い場合は決済が遅れ、設定を超える損失が生じることがあります。"],
  cap: ["单笔资金上限", "Per-fill cap", "1約定の予算上限"],
  stop: ["预算止损比例", "Budget loss stop", "予算の損切り率"],
  limit: ["开仓允许价差", "Opening price tolerance", "新規建て許容価格差"],
  level: ["逐仓杠杆", "Isolated leverage", "分離レバレッジ"],
  confirm: ["确认启用逐笔跟单", "Confirm fill copying", "約定コピーを開始"],
  estimated: ["止损触发亏损额", "Loss that triggers exit", "損切りを発動する損失額"],
  later: ["上次信号", "Last signal", "前回のシグナル"],
  closing: ["等待成交完成减仓", "Reduction pending", "部分決済待ち"],
  active: ["查看我的计划", "View my plans", "自分のプランを見る"],
  closingText: ["停止跟随，按可用盘口分批退出本计划，结算后将余额转回交易账户。", "Stop copying, close this plan as liquidity allows and return the proceeds to Trading.", "追従を終了し、流動性に応じて決済した後、残高を取引口座に戻します。"],
} as const;

export const fillsJa = Object.fromEntries(Object.values(words).map(([zh, , ja]) => [zh, ja]));
export const fillText = (t: Translate) => (key: keyof typeof words) => t(words[key][0], words[key][1]);
