import { useEffect, useRef } from "react";
import { IconX } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { diagnosticText } from "./locales/diagnostics";
import { platformText } from "./locales/strategyPlatform";
import { amount, pairName, tone, utc } from "./format";
import { useExchange } from "./data";
import { optionText } from "./locales/timedOptions";
import { percent } from "./ContractRisk";
import { SpotTerms } from "./SpotProgress";
import { copyReason, productLabel, sideLabel, useT, type Translate } from "./language";
import { automationEvent, templateName } from "./strategyLabels";
import type { Entry } from "./types";

export function entryLabel(e: Entry, t: Translate) {
  if (e.reward === "referral") return t("手续费返佣", "Fee rebate");
  if (e.reward === "first_fill") return t("首笔成交奖励", "First fill bonus");
  if (e.reward === "three_days") return t("三日交易奖励", "Three-day bonus");
  return automationEvent(e.kind, e.origin, t);
}

export function EntryDetail({ entry: e, onClose }: { entry: Entry; onClose: () => void }) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const { snapshot } = useExchange();
  const m = snapshot?.markets.find(row => row.symbol === e.symbol);
  const price = (v: string) => amount(v) + (m ? " " + m.quote : "");
  const money = (v: string) => amount(v) + " USDT";
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog className="help-dialog entry-detail" aria-labelledby="entry-title" ref={dialog}
    onClose={onClose} onClick={ev => { if (ev.target === dialog.current) dialog.current.close(); }}>
    <div>
      <button className="dialog-close icon-button" aria-label={t("关闭", "Close")} onClick={() => dialog.current?.close()}>
        <IconX size={19} /></button>
      <h2 id="entry-title">{entryLabel(e, t)} · #{e.sequence}</h2>
      <p>{utc(e.time, true)} UTC</p>
      <dl>
        {!!e.booked_at && e.booked_at !== e.time && <><dt>{t("入账时间 (UTC)", "Booked (UTC)")}</dt>
          <dd>{utc(e.booked_at, true)}</dd></>}
        {e.administrative && <><dt>{t("管理员调账", "Admin adjustment")}</dt><dd>{e.adjustment_id}</dd></>}
        {e.funding_change && <><dt>{t("资金账户变动", "Funding change")}</dt><dd>{money(e.funding_change)}</dd></>}
        {e.funding_balance && <><dt>{t("资金账户余额", "Funding balance")}</dt><dd>{money(e.funding_balance)}</dd></>}
        {e.previous_value && <><dt>{t("重置前权益", "Equity before reset")}</dt><dd>{money(e.previous_value)}</dd></>}
        {e.sent && e.received && <>
          <dt>{t("转出", "Sent")}</dt><dd>{amount(e.sent)} {e.from_asset}</dd>
          <dt>{t("收到", "Received")}</dt><dd>{amount(e.received)} {e.to_asset}</dd>
        </>}
        {e.leader && <>
          {e.template && <><dt>{t("策略模板", "Template")}</dt><dd>{templateName(e.template, t)}</dd></>}
          {e.bot && <><dt>{t("交易机器人", "Trading bots")}</dt>
            <dd>{e.bot === "grid" ? t("现货网格", "Spot grid") : t("定额定投", "Recurring buy")}</dd></>}
          {e.bot_settings?.bot === "grid" && <><dt>{t("网格数量", "Grid count")}</dt>
            <dd>{e.bot_settings.count} · {amount(e.bot_settings.lower)} – {amount(e.bot_settings.upper)}</dd></>}
          {e.bot_settings?.bot === "dca" && <><dt>{t("买入间隔", "Buy interval")}</dt>
            <dd>{e.bot_settings.interval_bars * 4}h</dd></>}
          {e.fixed && <><dt>{t("每笔上限", "Per buy")}</dt><dd>{money(e.fixed)}</dd></>}
          {e.origin !== "strategy" && e.origin !== "bot" && <><dt>{t("跟单交易员", "Lead trader")}</dt><dd>{e.alias || e.leader}</dd></>}
          {e.signal_at && e.bot !== "grid" && <><dt>{e.mode === "fills" ? t("来源成交时间", "Source fill time") : t("信号周期截止", "Bar close")}</dt><dd>{utc(e.signal_at, true)} UTC</dd></>}
          {e.signal_price && <><dt>{t("来源成交价", "Source fill price")}</dt><dd>{price(e.signal_price)}</dd></>}
          {e.budget && <><dt>{t("初始预算", "Budget")}</dt><dd>{money(e.budget)}</dd></>}
          {e.copy_change && <><dt>{t("计划现金变动", "Copy cash change")}</dt><dd>{money(e.copy_change)}</dd></>}
          {e.copy_cash && <><dt>{t("计划现金", "Copy cash")}</dt><dd>{money(e.copy_cash)}</dd></>}
          {e.copy_quantity && <><dt>{t("剩余持仓", "Remaining")}</dt><dd>{amount(e.copy_quantity)} {m?.base}</dd></>}
          {e.price && <><dt>{e.kind === "COPY_FUNDING" ? t("标记价格", "Mark price") : t("成交价格", "Fill price")}</dt><dd>{price(e.price)}</dd></>}
          {e.reason && <><dt>{t("原因", "Reason")}</dt>
            <dd>{e.mode === "fills" && e.reason === "SIGNAL" ? t("逐笔跟单", "Copy fills") : copyReason[e.reason] ? t(...copyReason[e.reason]) : e.reason}</dd></>}
          {e.plan_pnl != null && <><dt>{t("计划总损益", "Total plan P&L")}</dt>
            <dd className={tone(e.plan_pnl)}>{money(e.plan_pnl)}</dd></>}
        </>}
        {e.product && <><dt>{t("交易产品", "Product")}</dt>
          <dd>{m ? pairName(m) : e.symbol} · {t(...productLabel[e.product])}</dd></>}
        {e.side && <><dt>{t("方向", "Side")}</dt>
          <dd>{t(...sideLabel[e.side])}{e.leverage && " · " + e.leverage + "×"}</dd></>}
        {e.created_at != null && e.time !== e.created_at && <><dt>{t("委托时间 (UTC)", "Placed (UTC)")}</dt>
          <dd>{utc(e.created_at, true)}</dd></>}
        {e.quantity && e.plan?.timed_return_bps == null && <><dt>{t("数量", "Quantity")}</dt><dd>{amount(e.quantity)} {m?.base}</dd></>}
        <SpotTerms plan={e.plan} />
        {e.plan?.oco_limit ? <>
          <dt>{t("OCO 限价", "OCO limit")}</dt><dd>{price(e.plan.oco_limit)}</dd>
          {e.plan.oco_leg && <><dt>{t("OCO 生效委托", "Active OCO leg")}</dt>
            <dd>{e.plan.oco_leg === "limit" ? t("限价单", "Limit") : t("触发市价单", "Stop market")}</dd></>}
        </> : e.limit_price && <><dt>{t("委托价格", "Limit price")}</dt><dd>{price(e.limit_price)}</dd></>}
        {e.entry_price && <><dt>{e.product === "spot" ? t("成交价格", "Fill price") : t("开仓价格", "Entry price")}</dt>
          <dd>{price(e.entry_price)}</dd></>}
        {e.kind === "EXPIRED" && <>
          <dt>{t("结算取价时间 (UTC)", "Settlement sample (UTC)")}</dt><dd>{utc(e.time, true)}</dd>
          <dt>{t("到期兑付", "Gross payout")}</dt><dd>{money(e.amount)}</dd>
        </>}
        {e.strike && e.plan?.timed_return_bps == null && <><dt>{t("行权价", "Strike")}</dt><dd>{price(e.strike)}</dd></>}
        {e.expires_at && <><dt>{t("到期 (UTC)", "Expiry (UTC)")}</dt><dd>{utc(e.expires_at, true)}</dd></>}
        {e.plan?.timed_return_bps != null && <><dt>{optionText(t)("profit")}</dt><dd>{e.plan.timed_return_bps / 100}%</dd></>}
        {e.collateral && <><dt>{e.plan?.timed_return_bps != null ? optionText(t)("stake") :
          e.product === "options" ? t("权利金", "Premium") : t("本笔保证金", "Margin")}</dt>
          <dd>{money(e.collateral)}</dd></>}
        {e.price && ["CLOSED", "LIQUIDATED", "EXPIRED", "PARTIAL_CLOSE", "STOP_LOSS", "TAKE_PROFIT", "TRAILING"].includes(e.kind) && <>
          <dt>{e.product === "options" ? t("结算价格", "Settlement") : t("平仓价格", "Exit price")}</dt><dd>{price(e.price)}</dd></>}
        {e.fee != null && <><dt>{t("本笔手续费", "Event fee")}</dt><dd>{money(e.fee)}</dd></>}
        {e.plan?.margin_mode && <><dt>{t("保证金模式", "Margin mode")}</dt>
          <dd>{e.plan.margin_mode === "cross" ? t("全仓", "Cross") : t("逐仓", "Isolated")}</dd></>}
        {e.plan?.position_mode && <><dt>{t("持仓模式", "Position mode")}</dt>
          <dd>{e.plan.position_mode === "one_way" ? t("单向", "One-way") : t("双向", "Hedge")}</dd></>}
        {e.plan?.maintenance_rate && <><dt>{t("维持保证金率", "Maintenance rate")}</dt><dd>{percent(e.plan.maintenance_rate)}</dd></>}
        {e.funding_rate && <><dt>{t("资金费率", "Funding rate")}</dt><dd>{percent(e.funding_rate)}</dd></>}
        {e.funding != null && <><dt>{t("资金费", "Funding")}</dt><dd>{money(e.funding)}</dd></>}
        {e.plan?.stop_price && <><dt>{t("触发价", "Stop")}</dt><dd>{price(e.plan.stop_price)}</dd></>}
        {e.plan?.take_profit && <><dt>{t("止盈价", "Take profit")}</dt><dd>{price(e.plan.take_profit)}</dd></>}
        {e.plan?.stop_loss && <><dt>{t("止损价", "Stop loss")}</dt><dd>{price(e.plan.stop_loss)}</dd></>}
        {e.plan?.trail_pct && <><dt>{t("移动止损", "Trailing stop")}</dt><dd>{e.plan.trail_pct}%</dd></>}
        {e.realized_pnl != null && <><dt>{t("已实现净损益", "Net realized P&L")}</dt>
          <dd className={tone(e.realized_pnl)}>{money(e.realized_pnl)}</dd></>}
        <dt>{t("交易账户变动", "Trading change")}</dt><dd className={"entry-change " + tone(e.amount)}>{money(e.amount)}</dd>
        <dt>{t("交易账户余额", "Trading cash")}</dt><dd>{money(e.balance)}</dd>
      </dl>
      {!!e.fills?.length && <details className="fill-details">
        <summary>{t("逐档成交", "Depth fills")} · {e.fills.length}</summary>
        <dl>{e.fills.map((level, index) => <div key={index}>
          <dt>{price(level.price)}</dt><dd>{amount(level.quantity)} {m?.base}</dd>
        </div>)}</dl>
      </details>}
      {(e.id || e.copy_id || e.request_id) && <dl className="ledger-ids">
        {e.id && <><dt>{t("订单编号", "Order ID")}</dt><dd>{e.id}</dd></>}
        {e.copy_id && (e.origin === "strategy" ? <>
          <dt>{platformText(t)("strategyId")}</dt><dd><Link className="gold"
            to={"/strategies?tab=versions&plan=" + encodeURIComponent(e.copy_id)}>{e.copy_id}</Link></dd>
          {e.strategy_release && e.strategy_version != null && <>
            <dt>{diagnosticText(t)("release")}</dt><dd>v{e.strategy_version} · {e.strategy_release}</dd>
          </>}
          {!!e.portfolio_ids?.length && <>
            <dt>{platformText(t)("batch")}</dt><dd>{e.portfolio_ids.map(id =>
              <div key={id}><Link className="gold" to={"/strategies?tab=versions&plan=" + encodeURIComponent(id)}>{id}</Link></div>)}</dd>
          </>}
        </> : <><dt>{t("跟单编号", "Plan ID")}</dt><dd>{e.copy_id}</dd></>)}
        {e.parent_id && <><dt>{t("原委托", "Original order")}</dt><dd>{e.parent_id}</dd></>}
        {e.request_id && <><dt>{t("请求编号", "Request ID")}</dt><dd>{e.request_id}</dd></>}</dl>}
    </div>
  </dialog>;
}
