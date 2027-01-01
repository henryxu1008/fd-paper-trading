import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { Category, EventKind, Product, Side } from "./types";
import { disciplineErrors } from "./locales/discipline";
import { trialErrors } from "./locales/trial";
import { privacyLabel } from "./locales/privacy";
import japanese from "./locales/catalog";
import { traditional } from "./locales/traditional";
import { portuguese, spanish } from "./locales/spanishPortuguese";

export const languages = { zh: "简体中文", "zh-TW": "繁體中文", en: "English", ja: "日本語", es: "Español", "pt-BR": "Português (Brasil)" };
export type Language = keyof typeof languages;
export const htmlLang = (lang: Language) => lang === "zh" ? "zh-CN" : lang;
export const isLanguage = (value: unknown): value is Language =>
  typeof value === "string" && Object.prototype.hasOwnProperty.call(languages, value);
type Words = [string, string];
export type Translate = (chinese: string, english: string) => string;
const fromCatalog = (catalog: Readonly<Record<string, string>>): Translate =>
  (zh, en) => Object.hasOwn(catalog, zh) ? catalog[zh] : en;
export const translate: Record<Language, Translate> = {
  zh: zh => zh,
  en: (_, en) => en,
  "zh-TW": traditional,
  ja: fromCatalog(japanese),
  es: fromCatalog(spanish),
  "pt-BR": fromCatalog(portuguese),
};
export const useLanguage = create<{ lang: Language; set: (lang: Language) => void }>()(persist(
  set => ({ lang: "zh", set: lang => set({ lang }) }), {
    name: "fd-exchange-language",
    merge: (saved, current) => {
      const lang = (saved as { lang?: unknown } | null)?.lang;
      return isLanguage(lang) ? { ...current, lang } : current;
    },
  },
));
export const useT = () => useLanguage(state => translate[state.lang]);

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
  SIGNAL_EXPIRED: ["开仓信号已过期", "Opening signal expired"], SLIPPAGE_LIMIT: ["超出开仓允许价差", "Outside price tolerance"],
  MARKET_CLOSED: ["市场休市", "Market closed"], POSITION_LIMIT: ["已达持仓上限", "Position limit reached"],
  WAIT_FILL: ["等待下一笔公开成交", "Waiting for a shared fill"], PAUSED: ["暂停期间跳过开仓", "Opening skipped while paused"],
  SEQUENCE_GAP: ["等待缺失的成交记录", "Waiting for a missing receipt"], LIQUIDATED: ["触发强平", "Liquidation triggered"],
  SOURCE_ENDED: ["交易员已停止发布", "Trader stopped sharing"],
  MANUAL: ["手动结束", "Manual exit"], MIRROR: ["同步已有持仓", "Mirror existing position"],
  SIGNAL: ["策略成交", "Strategy fill"], TAKE_PROFIT: ["触发止盈", "Take profit"],
  STOP_LOSS: ["触发止损", "Stop loss"], NO_DEPTH: ["深度不足", "Insufficient depth"],
  TOO_SMALL: ["余额或下单量不足", "Insufficient balance or size"],
};
export const eventLabel: Record<EventKind, Words> = {
  COPY_OPEN: ["跟单开仓", "Copy opened"], COPY_CLOSE: ["跟单平仓", "Copy closed"], COPY_FUNDING: ["跟单资金费", "Copy funding"],
  COPY_PUBLISH: ["发布策略", "Strategy published"], COPY_UNPUBLISH: ["撤回策略", "Strategy withdrawn"],
  COPY_START: ["启用自动跟单", "Copy started"], COPY_PAUSE: ["暂停跟单", "Copy paused"],
  COPY_RESUME: ["恢复跟单", "Copy resumed"], COPY_EXIT: ["申请结束跟单", "Copy exit requested"],
  COPY_STOP: ["跟单结算", "Copy settled"], COPY_BUY: ["跟单买入", "Copy buy"],
  COPY_SELL: ["跟单卖出", "Copy sell"], COPY_SKIP: ["跳过跟单", "Copy skipped"],
  DEPOSIT: ["增加账户额度", "Account balance added"], WITHDRAW: ["扣减账户额度", "Account balance removed"],
  TRANSFER_IN: ["转入交易账户", "Transfer to trading"], TRANSFER_OUT: ["转入资金账户", "Transfer to funding"],
  CONVERT: ["货币兑换", "Conversion"], RESET: ["重置账户额度", "Balance reset"],
  GRANT: ["初始额度", "Starting credit"], HOLD: ["挂单冻结", "Order placed"],
  MARGIN: ["追加保证金", "Margin added"], PARTIAL_CLOSE: ["部分平仓", "Partial close"],
  FUNDING: ["资金费结算", "Funding"], PROTECT: ["调整止盈止损", "Protection updated"],
  TRAILING: ["移动止损", "Trailing stop"], TAKE_PROFIT: ["止盈平仓", "Take profit"], STOP_LOSS: ["止损平仓", "Stop loss"],
  CANCEL: ["撤单解冻", "Cancelled"], BUY: ["现货买入", "Spot buy"], SELL: ["现货卖出", "Spot sell"],
  OPEN: ["合约开仓", "Opened"], CLOSED: ["合约平仓", "Closed"], LIQUIDATED: ["强制平仓", "Liquidated"],
  PREMIUM: ["买入期权", "Option bought"], EXPIRED: ["到期结算", "Expired"],
};

const errors: Record<string, readonly [string, string]> = {
  ...disciplineErrors,
  ...trialErrors,
  privacy_email_mismatch: privacyLabel("privacy_email_mismatch"),
  privacy_blocked: privacyLabel("privacy_blocked"),
  factor_required: ["请输入动态验证码或备用码。", "Enter an authenticator or backup code."],
  invalid_factor: ["验证码无效或已使用，请重试。", "Invalid or used code. Try again."],
  factor_changed: ["验证器状态已变化，请刷新后重试。", "Authenticator settings changed. Refresh and try again."],
  enrollment_expired: ["绑定已过期，请重新开始。", "Setup expired. Start again."],
  factor_unavailable: ["验证器密钥不可用，请使用备用码或联系管理员。", "Authenticator key unavailable. Use a backup code or contact support."],
  invalid_strategy: ["请检查策略参数和交易数量。", "Check strategy parameters and size."],
  strategy_version: ["请重新核对版本、策略状态和未结订单。相同参数无需重复保存。",
    "Review versions, strategy state and open orders. Identical settings need only be saved once."],
  plan_limit: ["策略与社区跟单最多共 10 个。", "Up to 10 strategies and trader plans."],
  alias_taken: ["昵称已被占用，请换一个。", "Nickname already taken."],
  trader_unavailable: ["此策略已撤回或无法跟随。", "This strategy is unavailable for copying."],
  trader_pending: ["来源策略尚未完成本期结算，请稍后刷新再试。", "The source strategy is still processing this bar. Refresh and retry shortly."],
  invalid_referral: ["邀请码无效，请核对或留空。", "Check the invitation code or leave it blank."],
  no_reward: ["当前没有可领取的奖励。", "No rewards available."],
  season_changed: ["新赛季已开始，请刷新。", "Refresh for the new season."],
  ticket_changed: ["工单状态已变化，请刷新。", "Ticket status changed. Refresh to continue."],
  incorrect_password: ["当前密码不正确。", "Incorrect current password."],
  same_password: ["新密码不能与当前密码相同。", "Choose a different password."],
  invalid_recovery: ["邮箱或恢复码有误，或恢复码已失效。", "Incorrect email or invalid recovery code."],
  session_not_found: ["登录会话已结束，请刷新。", "Session ended. Refresh this page."],
  invalid_adjustment: ["请核对调账金额。", "Check the adjustment amount."],
  protected_admin: ["不能对管理员账户执行此操作。", "Administrator accounts are protected."],
  account_changed: ["账户状态已变化，请刷新。", "Account status changed. Refresh this page."],
  revision_changed: ["内容已更新，请刷新后重试。", "Content changed. Refresh and try again."],
  identity_materials_expired: ["审核材料已失效，请用户重新提交。", "The review materials expired. Ask the user to resubmit."],
  identity_materials_unread: ["请先打开本次申请的证件材料。", "Open the identity documents for this submission first."],
  identity_intake_unavailable: ["证件资料提交暂未开通。", "Identity document submission is unavailable."],
  identity_materials_unavailable: ["暂时无法打开审核材料。", "The identity documents could not be opened."],
  invalid_identity_upload: ["请检查 CPF 与证件照片后重试。", "Check the CPF and document photos and try again."],
  inactive_user: ["请先启用该账户。", "Enable this account first."],
  activity_locked: ["已有用户报名，仅可修改发布状态。", "People have joined. Only publication status can change."],
  activity_closed: ["当前活动未开放。", "This event is not open."],
  enrollment_closed: ["周赛报名已暂停。", "Contest entry is paused."],
  claims_closed: ["奖励和返佣领取已暂停。", "Bonus and rebate claims are paused."],
  invalid_window: ["结束时间必须晚于开始时间。", "The end must be after the start."],
  forbidden: ["无权执行此操作。", "Access denied."],
  invalid_range: ["请选择截至今天、最多 366 天的复盘区间。", "Select up to 366 days through today."],
  conflict: ["请求已变更，请先核对操作审计。", "Request changed. Check the audit log."],
  invalid_alert: ["请选择高于或低于当前价格的有效目标价。", "Choose a valid target above or below the current mark."],
  duplicate_alert: ["该价格提醒已存在。", "This alert is already active."],
  too_many_alerts: ["每个账户最多可有 30 条生效中的提醒。", "Up to 30 active alerts per account."],
  alert_missing: ["提醒已触发或已删除。", "Alert was triggered or removed."],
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
  invalid_oco: ["OCO 需要未成交的限价和反向触发价，不能叠加保护单。", "Use a resting limit and an opposite stop without other protection."],
  mode_locked: ["请先撤销该品种的合约挂单并平仓，再切换模式。", "Cancel pending orders and close positions on this instrument before switching modes."],
  opposite_position: ["单向模式下请先撤销反向委托并平仓。", "Cancel opposite orders and close the opposite side in one-way mode."],
  risk_limit: ["超过风险限额，请降低数量或杠杆。", "Risk limit exceeded. Reduce size or leverage."],
  cross_margin: ["全仓保证金不足，请降低金额或减仓。", "Insufficient cross margin. Reduce the amount or position."],
  risk_stale: ["全仓报价暂不可用，请等待行情恢复。", "Cross margin quotes are stale. Wait for a fresh quote."],
  feed_stale: ["行情过期，已暂停交易。仍可撤单。", "Trading paused for stale data. You can still cancel orders."],
  no_depth: ["本档盘口已用尽，请等待新报价。", "Depth exhausted. Wait for a fresh quote."],
  fok_unfilled: ["当前深度无法全部成交，FOK 已拒绝。", "Insufficient depth for a full fill. FOK rejected."],
  post_only_cross: ["该限价将立即成交，Post Only 已拒绝。", "This limit would trade immediately. Post Only rejected."],
  invalid_execution: ["请检查执行方式、拆单数量及时间间隔。", "Check the execution policy, slice size and interval."],
  invalid_trigger: ["买入触发价需高于卖一，卖出触发价需低于买一。", "Buy stops must exceed the ask and sell stops must be below the bid."],
  invalid_credentials: ["邮箱或密码错误。", "Incorrect email or password."],
  email_exists: ["该邮箱已注册，请登录。", "Email already registered. Please log in."],
  user_inactive: ["账户已停用。", "Account disabled."],
  insufficient_usdt: ["可用余额不足，请减少数量。", "Insufficient account balance. Reduce quantity."],
  insufficient_position: ["可卖数量不足，请检查冻结中的委托。", "Insufficient available holdings. Check pending orders."],
  invalid_limit: ["请检查限价及小数位数。", "Check the limit price and its precision."],
  invalid_quantity: ["请输入有效数量。", "Enter a valid quantity."],
  premium_budget: ["权利金超过预算，请核对新报价。", "The premium exceeds your budget. Check the new quote."],
  option_terms_changed: ["盈利比例设置已更新，请刷新后重新核对。", "Profit rates were updated. Refresh and review before retrying."],
  minimum_order: ["委托价值至少为 1 USDT。", "Order value must be at least 1 USDT."],
  order_changed: ["原单已变化，请重新核对剩余数量和限价。", "The order changed. Check its remaining size and price."],
  order_unchanged: ["请输入不同的限价或剩余数量。", "Change the price or remaining size."],
  replace_unsupported: ["仅支持修改普通现货 GTC 限价单。", "Only regular GTC spot limits can be replaced."],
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

export function errorCode(err: unknown) {
  return (err as { response?: { data?: { error?: { code?: string } } } })?.response?.data?.error?.code;
}

export function localError(err: unknown, t: Translate) {
  const code = errorCode(err);
  return code && Object.hasOwnProperty.call(errors, code) ? t(...errors[code])
    : t("操作未完成，请检查连接并重试。", "Could not complete the request. Check the connection and retry.");
}
