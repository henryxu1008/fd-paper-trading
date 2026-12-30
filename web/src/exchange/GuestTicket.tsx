import Decimal from "decimal.js";
import { Link, useLocation } from "react-router-dom";
import { estimate } from "./estimate";
import { amount, fmt } from "./format";
import { directions, ticketSide } from "./routes";
import { productLabel, sideLabel, useT } from "./language";
import { currentQuote } from "./marketSnapshot";
import type { Market, Snapshot, Product, Side } from "./types";

// Keep guest examples structurally separate from commands, account state,
// confirmation dialogs and trade shortcuts. Reuse the paper fee calculator.
function Example({ market: m, product, snapshot, positive, points }: {
  market: Market; product: Product; snapshot: Snapshot; positive: boolean; points: boolean;
}) {
  const t = useT();
  const { rules, detail } = snapshot;
  const options = product === "options";
  const price = options ? m.price : positive ? m.ask : m.bid;
  if (!currentQuote(m) || !m.observed_at || !(Number(price) > 0)) return <p>{t("暂无可用报价。", "Quote unavailable.")}</p>;
  const step = new Decimal(rules.quantity_step);
  const qty = Decimal.max(step, new Decimal(100).mul(m.quote_per_usdt).div(price).div(step).floor().mul(step)).toFixed();
  const levels = !options && detail?.symbol === m.symbol ? (positive ? detail.book.asks : detail.book.bids) : undefined;
  const calc = estimate({ product, positive, market: m, rules, levels,
    leverage: 2, offset: points ? 5 : 0, duration: 60 }, qty);
  return <>
    <label className="input-row"><span>{t("示例数量", "Example size")}</span>
      <input readOnly tabIndex={0} value={qty} /><span>{m.base}</span></label>
    <dl className="example-details">
      <div><dt>{options ? t("行权价", "Strike") : t("参考成交价", "Estimated price")}</dt>
        <dd>{fmt((options ? calc.strike : calc.price).toFixed(), m.precision)} {m.quote}</dd></div>
      {options ? <div><dt>{t("权利金", "Premium")} · 60s</dt><dd>{amount(calc.premium.toFixed())} USDT</dd></div> : <>
        {product === "futures" && <div><dt>{t("保证金", "Margin")} · 2×</dt><dd>{amount(calc.margin.toFixed())} USDT</dd></div>}
        <div><dt>{t("手续费", "Fee")}</dt><dd>{amount(calc.fee.toFixed())} USDT</dd></div>
        <div><dt>{calc.selling ? t("预计收到", "Est. received") : t("预计占用", "Est. cost")}</dt>
          <dd>{amount(calc.cash.toFixed())} USDT</dd></div>
      </>}
    </dl>
    {!options && calc.left.gt(0) && <p>{t("盘口不足，示例只计可成交部分。", "Limited depth. Only the fillable part is shown.")}</p>}
  </>;
}

export function GuestTicket({ market, product, snapshot, points, stale }: {
  market: Market; product: Product; snapshot: Snapshot; points: boolean; stale: boolean;
}) {
  const t = useT();
  const { pathname, search, hash } = useLocation();
  const state = { from: pathname + search + hash };
  const side = ticketSide(product, search);
  const heading = t("模拟订单示例", "Paper order example");
  return <section className="login-prompt guest-ticket" aria-label={heading}>
    <h3>{heading}<span>{t(...productLabel[product])}</span></h3>
    <nav className="example-sides" aria-label={t("示例方向", "Example side")}>
      {directions[product].map(value => {
        const next = new URLSearchParams(search);
        next.set("side", value);
        return <Link key={value} to={{ pathname, search: next.toString(), hash }} replace preventScrollReset
          aria-current={value === side ? "true" : undefined}>{t(...sideLabel[value.toUpperCase() as Side])}</Link>;
      })}
    </nav>
    {stale ? <p>{t("行情已过期，等待更新", "Quotes are stale. Waiting for updates.")}</p> :
      <Example market={market} product={product} snapshot={snapshot} positive={side === directions[product][0]} points={points} />}
    <p>{t("示例只读，不会提交订单。登录后可使用练习金模拟交易。", "Read-only example. Log in to place paper orders with practice funds.")}</p>
    <Link className="primary" state={state} to="/login">{t("登录", "Log in")}</Link>
    <Link className="gold" state={state} to="/register">{t("没有账户？立即注册", "New here? Sign up")}</Link>
  </section>;
}
