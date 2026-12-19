import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { Category, EventKind, Product, Side } from "./types";

export type Language = "zh" | "en";
type Words = [string, string];
export type Translate = (chinese: string, english: string) => string;
const chinese: Translate = zh => zh;
const english: Translate = (_, en) => en;
export const useLanguage = create<{ lang: Language; set: (lang: Language) => void }>()(persist(
  set => ({ lang: "zh", set: lang => set({ lang }) }), { name: "fd-exchange-language" },
));
export const useT = () => useLanguage(state => state.lang === "zh" ? chinese : english);

export const categoryLabel: Record<Category, Words> = {
  commodities: ["大宗商品", "Commodities"], crypto: ["加密货币", "Crypto"],
  stock: ["股票", "Stocks"], forex: ["外汇", "Forex"],
};
export const productLabel: Record<Product, Words> = {
  spot: ["现货", "Spot"], futures: ["永续合约", "Perpetual"], options: ["期权交易", "Options"],
};
export const sideLabel: Record<Side, Words> = {
  BUY: ["买入", "Buy"], SELL: ["卖出", "Sell"], LONG: ["开多", "Long"], SHORT: ["开空", "Short"],
  CALL: ["看涨", "Call"], PUT: ["看跌", "Put"],
};
export const copyReason: Record<string, Words> = {
  MANUAL: ["手动结束", "Manual exit"], MIRROR: ["同步已有持仓", "Mirror existing position"],
  SIGNAL: ["策略成交", "Strategy fill"], TAKE_PROFIT: ["触发止盈", "Take profit"],
  STOP_LOSS: ["触发止损", "Stop loss"], NO_DEPTH: ["深度不足", "Insufficient depth"],
  TOO_SMALL: ["余额或下单量不足", "Insufficient balance or size"],
};
export const eventLabel: Record<EventKind, Words> = {
  COPY_START: ["启用自动跟单", "Copy started"], COPY_PAUSE: ["暂停跟单", "Copy paused"],
  COPY_RESUME: ["恢复跟单", "Copy resumed"], COPY_EXIT: ["申请结束跟单", "Copy exit requested"],
  COPY_STOP: ["跟单结算", "Copy settled"], COPY_BUY: ["跟单买入", "Copy buy"],
  COPY_SELL: ["跟单卖出", "Copy sell"], COPY_SKIP: ["跳过跟单", "Copy skipped"],
  DEPOSIT: ["模拟充值", "Practice deposit"], WITHDRAW: ["模拟提现", "Practice withdrawal"],
  TRANSFER_IN: ["转入交易账户", "Transfer to trading"], TRANSFER_OUT: ["转入资金账户", "Transfer to funding"],
  CONVERT: ["货币兑换", "Conversion"], RESET: ["重置练习金", "Practice reset"],
  GRANT: ["初始练习金", "Practice credit"], HOLD: ["挂单冻结", "Order placed"],
  MARGIN: ["追加保证金", "Margin added"], PARTIAL_CLOSE: ["部分平仓", "Partial close"],
  FUNDING: ["资金费结算", "Funding"], PROTECT: ["调整止盈止损", "Protection updated"],
  TRAILING: ["移动止损", "Trailing stop"], TAKE_PROFIT: ["止盈平仓", "Take profit"], STOP_LOSS: ["止损平仓", "Stop loss"],
  CANCEL: ["撤单解冻", "Cancelled"], BUY: ["现货买入", "Spot buy"], SELL: ["现货卖出", "Spot sell"],
  OPEN: ["合约开仓", "Opened"], CLOSED: ["合约平仓", "Closed"], LIQUIDATED: ["强制平仓", "Liquidated"],
  PREMIUM: ["买入期权", "Option bought"], EXPIRED: ["到期结算", "Expired"],
};

const errors: Record<string, Words> = {
  invalid_copy: ["请检查预算、每笔金额和保护比例。", "Check the budget, buy amount and percentages."],
  already_copying: ["已存在该交易员的跟单计划。", "An active plan already exists."],
  copy_state: ["计划状态已变化，请刷新。", "The plan changed. Refresh and try again."],
  wallet_changed: ["余额已变化，请重新核对。", "Review your updated balances."],
  wallet_in_use: ["请先清空持仓和委托、结束跟单并将其他货币换回 USDT。", "Close trades, stop copying and convert currency balances first."],
  invalid_conversion: ["请核对兑换币种和金额。", "Check the currencies and amount."],
  currency_dust: ["剩余金额低于可兑换精度，请选择 100%。", "Select 100% to avoid leaving a non-convertible balance."],
  insufficient_asset: ["该币种余额不足。", "Insufficient currency balance."],
  insufficient_funding: ["资金账户余额不足。", "Insufficient funding balance."],
  minimum_conversion: ["单次兑换至少等值 10 USDT。", "Minimum conversion is 10 USDT."],
  invalid_protection: ["请核对止盈、止损方向和移动比例。", "Check protective prices and trailing percentage."],
  feed_stale: ["行情过期，已暂停交易。仍可撤单。", "Trading paused for stale data. You can still cancel orders."],
  no_depth: ["本档盘口已用尽，请等待新报价。", "Depth exhausted. Wait for a fresh quote."],
  invalid_trigger: ["买入触发价需高于卖一，卖出触发价需低于买一。", "Buy stops must exceed the ask and sell stops must be below the bid."],
  invalid_credentials: ["邮箱或密码错误。", "Incorrect email or password."],
  email_exists: ["该邮箱已注册，请登录。", "Email already registered. Please log in."],
  user_inactive: ["账户已停用。", "Account disabled."],
  insufficient_usdt: ["可用练习金不足，请减少数量。", "Insufficient practice funds. Reduce quantity."],
  insufficient_position: ["可卖数量不足，请检查冻结中的委托。", "Insufficient available holdings. Check pending orders."],
  invalid_limit: ["请检查限价及小数位数。", "Check the limit price and its precision."],
  invalid_quantity: ["请输入有效数量。", "Enter a valid quantity."],
  minimum_order: ["委托价值至少为 1 USDT。", "Order value must be at least 1 USDT."],
  not_pending: ["订单已处理，请查看流水。", "Order no longer pending. Check the ledger."],
  not_active: ["仓位已结算，请查看流水。", "Position already settled. Check the ledger."],
  stale_price: ["报价已过期，请确认新价格后重新提交。", "Quote expired. Review the new price and resubmit."],
  market_closed: ["当前休市，仅可卖出或平仓。", "Market closed. Sales and closes only."],
  expiry_closed: ["到期时间处于休市时段，请选择其他期限。", "Expiry falls outside market hours."],
  rate_limited: ["请求过于频繁，请稍后重试。", "Too many requests. Try again shortly."],
  validation_error: ["输入格式有误，请检查后重试。", "Check the input format and try again."],
  too_many_active: ["请先平仓或撤销挂单。", "Close a position or cancel a pending order first."],
  idempotency_conflict: ["请求编号已占用，请核对订单记录。", "Request ID already used. Check the ledger."],
};

export function localError(err: unknown, t: Translate) {
  const code = (err as { response?: { data?: { error?: { code: string } } } })?.response?.data?.error?.code;
  return code && Object.hasOwnProperty.call(errors, code) ? t(...errors[code])
    : t("操作未完成，请检查连接并重试。", "Could not complete the request. Check the connection and retry.");
}
