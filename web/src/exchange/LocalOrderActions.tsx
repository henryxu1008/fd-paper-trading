import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import Decimal from "decimal.js";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { estimate, limitQuote, marketAllows, validAmount } from "./estimate";
import { amount, pairName } from "./format";
import { sideLabel, useT } from "./language";
import type { Market, OpenTrade } from "./types";
import "./experience.css";

type Limit = OpenTrade & { product: "spot"; limit_price: string; side: "BUY" | "SELL" };

export function canReplace(order?: OpenTrade): order is Limit {
  // Older servers have no replace endpoint. Fail closed if capability is absent.
  return order?.replaceable === true && order.status === "PENDING" && order.product === "spot" &&
    !!order.limit_price && (order.side === "BUY" || order.side === "SELL");
}

type Draft = { order: Limit; owner: string; market: Market; trigger: HTMLButtonElement };

// Always edit a frozen remainder. A private update may close the order or
// change its unfilled size between opening this dialog and obtaining Web Locks.
function ReplaceDialog({ draft, close }: { draft: Draft; close: () => void }) {
  const t = useT();
  const { order, market } = draft;
  const issueId = useId();
  const summaryId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const priceField = useRef<HTMLInputElement>(null);
  const { portfolio, snapshot, busy, stale, unavailable, actionError, run } = useExchange();
  const current = portfolio?.active.find(item => item.id === order.id);
  const quote = snapshot?.markets.find(m => m.symbol === order.symbol);
  const [price, setPrice] = useState(() => new Decimal(order.limit_price).toFixed());
  const [size, setSize] = useState(() => new Decimal(order.quantity).toFixed());
  const [reviewAt, review] = useState<number>();
  const [rejected, reject] = useState(false);
  const [submitting, submit] = useState(false);
  const inFlight = useRef(false);
  const changed = draft.owner !== portfolio?.user.id || !canReplace(current) ||
    current.quantity !== order.quantity || current.limit_price !== order.limit_price;
  const buying = order.side === "BUY";
  const confirmed = reviewAt !== undefined;
  const previewed = useRef(false);
  useLayoutEffect(() => {
    // The preview button is replaced, so leaving focus there drops keyboard
    // users on the document body. Focus text rather than an executable action.
    if (confirmed) heading.current?.focus();
    else if (previewed.current) priceField.current?.focus();
    previewed.current = confirmed;
  }, [confirmed]);
  const expired = confirmed && (!snapshot || snapshot.time < reviewAt || snapshot.time - reviewAt > 16);
  const priced = validAmount(price, market.precision);
  const sized = validAmount(size);
  const requested = priced ? new Decimal(price) : undefined;
  // Use the ticket's existing rounding and conversion rules. Show the resting
  // GTC scenario even when the live book could fill part at a better price.
  const reserve = requested && sized && snapshot ? estimate({
    product: "spot", positive: buying, market: quote ?? market, rules: snapshot.rules, limit: price,
    levels: [], execution: { time_in_force: "GTC" }, leverage: 1, duration: 60, offset: 0,
  }, size) : undefined;
  const unit = buying ? "USDT" : market.base;
  const reusable = buying ? order.collateral : order.quantity;
  const total = reserve && (buying ? reserve.cash : new Decimal(size));
  const delta = total?.minus(reusable);
  const available = buying ? portfolio?.risk?.spendable ?? portfolio?.available
    : portfolio?.holdings.find(h => h.symbol === market.symbol)?.available ?? "0";
  const eligible = quote && marketAllows(quote, !buying) && requested
    ? limitQuote(buying, requested, new Decimal(buying ? quote.ask : quote.bid)) : undefined;
  const atAsk = buying && sized && eligible?.crossing && !order.plan?.post_only
    ? eligible.basis.times(size).div(market.quote_per_usdt) : undefined;
  const issue = changed ? t("原单已变化，请重新核对剩余数量和限价。", "The order changed. Check its remaining size and price.")
    : stale || unavailable || !quote || !marketAllows(quote, !buying) || expired ? t("报价已过期，请确认新价格后重新提交。", "Quote expired. Review the new price and resubmit.")
    : !priced ? t("请检查限价及小数位数。", "Check the limit price and its precision.")
    : !sized ? t("请输入有效数量。", "Enter a valid quantity.")
    : new Decimal(price).eq(order.limit_price) && new Decimal(size).eq(order.quantity)
    ? t("请输入不同的限价或剩余数量。", "Change the price or remaining size.")
    : order.plan?.post_only && eligible?.crossing
    ? t("该限价将立即成交，Post Only 已拒绝。", "This limit would trade immediately. Post Only rejected.")
    : buying && eligible?.basis.times(size).lt(market.quote_per_usdt)
    ? t("委托价值至少为 1 USDT。", "Order value must be at least 1 USDT.")
    : !buying && delta?.gt(available ?? "0") ? t("可卖数量不足。", "Insufficient holdings.")
    : buying && !eligible?.crossing && delta?.gt(available ?? "0")
    ? t("可用练习金不足。", "Insufficient practice funds.") : "";
  async function confirm() {
    if (!confirmed || issue || busy || inFlight.current) return;
    inFlight.current = true;
    submit(true);
    const outcome = await run({ action: "replace", id: order.id, quoted_at: reviewAt,
      expected_quantity: order.quantity, expected_limit_price: order.limit_price, quantity: size, limit_price: price });
    if (outcome !== "rejected") { close(); return; }
    inFlight.current = false;
    submit(false);
    review(undefined);
    reject(true);
  }
  return <Dialog title={t("修改限价单", "Replace limit order")} busy={submitting} close={close}>
    <div className="replace-ticket">
      <header><strong>{pairName(market)}</strong>
        <span className={buying ? "up" : "down"}>{t(...sideLabel[order.side])}</span>
        <span>GTC{order.plan?.post_only && " · Post Only"}</span>
        {order.plan?.queue && <span>{t("模拟盘口排队", "Simulate queue priority")}</span>}
      </header>
      <p>{t("原单", "Original order")} <code>{order.id}</code></p>
      {confirmed && <h3 ref={heading} tabIndex={-1} aria-describedby={summaryId}>{t("核对改单", "Check replacement")}</h3>}
      <dl id={summaryId} className="change-summary">
        <div><dt>{t("委托价格", "Limit price")} · {market.quote}</dt>
          <dd>{amount(order.limit_price)}{confirmed && <> → <strong>{amount(price)}</strong></>}</dd></div>
        <div><dt>{t("剩余数量", "Remaining")} · {market.base}</dt>
          <dd>{amount(order.quantity)}{confirmed && <> → <strong>{amount(size)}</strong></>}</dd></div>
      </dl>
      {!confirmed && <>
        <label className="input-row"><span>{t("新限价", "New limit")}</span>
          <input ref={priceField} value={price} inputMode="decimal" maxLength={16} aria-invalid={!priced} aria-describedby={!priced ? issueId : undefined}
            onChange={e => { reject(false); setPrice(e.target.value.trim()); }} /><span>{market.quote}</span></label>
        <label className="input-row"><span>{t("新剩余量", "New remaining size")}</span>
          <input value={size} inputMode="decimal" maxLength={16} aria-invalid={!sized} aria-describedby={!sized ? issueId : undefined}
            onChange={e => { reject(false); setSize(e.target.value.trim()); }} /><span>{market.base}</span></label>
      </>}
      <div className="form-row">{t("名义价值", "Notional")} <b>{amount(reserve?.notional.toFixed())} USDT</b></div>
      {atAsk && <div className="form-row">{t("按卖一价核验", "Order value at ask")} <b>{amount(atAsk.toFixed())} USDT</b></div>}
      {confirmed && reserve && total && delta && <dl className="change-summary">
        <div><dt>{t("预计手续费", "Estimated fee")}</dt><dd>{amount(reserve.fee.toFixed())} USDT</dd></div>
        <div><dt>{t("原单可复用", "Reusable reservation")}</dt><dd>{amount(reusable)} {unit}</dd></div>
        <div><dt>{t("按限价全部挂单时冻结", "Reserved if fully resting")}</dt><dd>{amount(total.toFixed())} {unit}</dd></div>
        <div><dt>{delta.lt(0) ? t("预计释放", "Estimated release") : t("预计新增占用", "Additional reservation")}</dt>
          <dd><strong>{amount(delta.abs().toFixed())} {unit}</strong></dd></div>
      </dl>}
      <p>{t("已成交部分保持不变。新单可能立即成交，未成交部分重新排队。",
        "Previous fills stay unchanged. The new order can fill immediately. Any remainder rejoins the queue.")}</p>
      {!submitting && (issue || rejected) && <p id={issueId} className="down" role="alert">{issue || actionError ||
        t("请求未完成，请关闭弹窗查看提示和最新流水。", "Close the dialog to check the notice and ledger.")}</p>}
      <div className="workflow-actions">
        <button type="button" className="outline" disabled={submitting}
          onClick={() => confirmed && !changed ? review(undefined) : close()}>
          {confirmed && !changed ? t("返回修改", "Edit again") : t("放弃修改", "Discard changes")}</button>
        {confirmed ? <button key="commit" type="button" className="primary" disabled={!!issue || submitting || busy}
          onClick={() => void confirm()}>{t("确认模拟改单", "Confirm paper replacement")}</button>
        : <button key="preview" type="button" className="primary" disabled={!!issue || busy || !snapshot}
          onClick={() => review(snapshot?.time)}>{t("预览改单", "Review replacement")}</button>}
      </div>
    </div>
  </Dialog>;
}

export function useLocalOrderActions() {
  const t = useT();
  const { busy, stale, unavailable, portfolio, snapshot, run } = useExchange();
  const [draft, edit] = useState<Draft>();
  const active = useMemo(() => new Map(portfolio?.active.map(order => [order.id, order])), [portfolio?.active]);
  const markets = useMemo(() => new Map(snapshot?.markets.map(m => [m.symbol, m])), [snapshot?.markets]);
  const close = () => {
    edit(undefined);
    if (draft?.trigger.isConnected) requestAnimationFrame(() => draft.trigger.focus({ preventScroll: true }));
  };
  function buttons(id: string, after?: () => void) {
    const order = active.get(id);
    const market = order && markets.get(order.symbol);
    return <span className="local-order-actions">
      {portfolio && market && canReplace(order) &&
        <button type="button" className="text-action" disabled={stale || busy || unavailable || !marketAllows(market, order.side === "SELL")}
          onClick={event => {
            edit({ order, owner: portfolio.user.id, market, trigger: event.currentTarget });
            after?.();
          }}>{t("改单", "Replace")}</button>}
      <button type="button" className="text-action" disabled={busy || unavailable}
        onClick={() => { void run({ action: "cancel", id }); after?.(); }}>{t("撤单", "Cancel")}</button>
    </span>;
  }
  return { buttons, editor: draft && <ReplaceDialog draft={draft} close={close} /> };
}
