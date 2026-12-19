import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { IconClockPause, IconInfoCircle } from "@tabler/icons-react";
import { useExchange } from "./data";
import { amount, fmt, period } from "./format";
import { useT, productLabel } from "./language";
import { estimate, validAmount } from "./estimate";
import { Loading } from "./ui";
import type { Action, Market, Portfolio, Product, Snapshot } from "./types";

interface TicketProps {
  product: Product;
  market: Market;
  snapshot: Snapshot;
  limit: string | undefined;
  setLimit: (v?: string) => void;
}

function OrderForm({ product, market: m, snapshot, limit, setLimit, wallet, points }: TicketProps & {
  wallet: Portfolio;
  points: boolean;
}) {
  const t = useT();
  const { run, stale, unavailable, busy, checking, placed } = useExchange();
  const [params, setParams] = useSearchParams();
  const [qty, setQty] = useState("");
  const [leverage, setLeverage] = useState(5);
  const [duration, setDuration] = useState(300);
  const [offset, setOffset] = useState("10");
  const [attempt, setAttempt] = useState(false);
  useEffect(() => {
    setQty("");
    setAttempt(false);
  }, [placed]);
  const { rules } = snapshot;
  const spot = product === "spot";
  const options = product === "options";
  const positive = params.get("side") !== (spot ? "sell" : options ? "put" : "short");
  const liquidation = snapshot.detail?.liquidation?.[positive ? "LONG" : "SHORT"][leverage];
  const labelUp = spot ? t("买入", "Buy") : options ? t("看涨", "Call") : t("开多", "Long");
  const labelDown = spot ? t("卖出", "Sell") : options ? t("看跌", "Put") : t("开空", "Short");
  const ticks = points && /^\d{1,3}$/.test(offset) ? Number(offset) : 0;
  const validTicks = !points || ticks >= 1 && ticks <= 100;
  const calc = estimate({ product, market: m, positive, leverage, limit, duration, rules, offset: ticks }, qty);
  const available = calc.selling ? wallet.holdings.find(h => h.symbol === m.symbol)?.available ?? "0" : wallet.available;
  const disabled = stale || unavailable || busy || (!m.open && !calc.selling);
  const invalid = limit !== undefined && !validAmount(limit, m.precision) ?
    t(`限价必须为正，最多 ${m.precision} 位小数。`, `Enter a positive limit with up to ${m.precision} decimal places.`)
    : !validTicks ? t("请输入 1 至 100 的整数点数。", "Enter 1 to 100 whole ticks.")
    : !validAmount(qty) ? t("请输入正数，最多 9 位整数、6 位小数。", "Use a positive quantity with up to 9 whole and 6 decimal digits.")
    : !calc.selling && calc.notional.lt(1) ? t("委托价值至少为 1 USDT。", "Order value must be at least 1 USDT.")
    : calc.selling && Number(qty) > Number(available) ? t("可卖数量不足。", "Insufficient holdings.")
    : !calc.selling && calc.cash.gt(available) ? t("可用练习金不足。", "Insufficient practice funds.") : "";
  const choose = (up: boolean) => {
    const next = new URLSearchParams(params);
    next.set("side", spot ? up ? "buy" : "sell" : options ? up ? "call" : "put" : up ? "long" : "short");
    setParams(next, { replace: true });
    setAttempt(false);
    setQty("");
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    setAttempt(true);
    if (invalid || disabled) return;
    const common = { symbol: m.symbol, quantity: qty, quoted_at: snapshot.time };
    const command: Action = { action: "place", order:
      product === "spot" ? { ...common, product, side: positive ? "BUY" : "SELL", limit_price: limit } :
      product === "futures" ? { ...common, product, side: positive ? "LONG" : "SHORT", leverage } :
        { ...common, product, side: positive ? "CALL" : "PUT", duration, offset_ticks: ticks } };
    await run(command);
  }

  return <form onSubmit={submit}>
    <fieldset disabled={busy}>
      <div className="direction">
        <button type="button" aria-pressed={positive} onClick={() => choose(true)}>{labelUp}</button>
        <button type="button" aria-pressed={!positive} onClick={() => choose(false)}>{labelDown}</button>
      </div>
      {spot && <div className="order-kinds">
        <button type="button" aria-pressed={limit === undefined} onClick={() => setLimit()}>{t("市价单", "Market")}</button>
        <button type="button" aria-pressed={limit !== undefined} onClick={() => setLimit(limit ?? m.price)}>{t("限价单", "Limit")}</button>
      </div>}
      {product === "futures" && <label className="form-row">
        {t("逐仓杠杆", "Isolated leverage")}
        <select value={leverage} onChange={e => setLeverage(Number(e.target.value))}>
          {rules.leverages.map(v => <option key={v} value={v}>{v}×</option>)}
        </select>
      </label>}
      {options && <>
        <div className="form-row"><span>{t("到期时间", "Expiry")}</span>
          <div className="order-kinds">
            {Object.keys(rules.premiums).map(v => <button key={v} type="button" aria-pressed={duration === Number(v)}
              onClick={() => setDuration(Number(v))}>{period(Number(v))}</button>)}
          </div>
        </div>
        {points && <label className="input-row">
          <span>{t("偏移点数", "Strike offset")}</span>
          <input inputMode="numeric" maxLength={3} placeholder="1 – 100" value={offset}
            onChange={e => setOffset(e.target.value)} />
          <span>× {10 ** -m.precision}</span>
        </label>}
      </>}
      <div className="form-row">
        <span>{calc.selling ? t("可卖", "Available to sell") : t("可用练习金", "Available")}</span>
        <Link to="/wallet">{amount(available)} {calc.selling ? m.base : "USDT"}</Link>
      </div>
      {limit === undefined ? <div className="form-row">
        <span>{options ? t("预计行权价", "Est. strike") : t("预计成交价", "Est. fill")}</span>
        <b>{validTicks ? fmt((options ? calc.strike : calc.price).toFixed(), m.precision) : "—"} {m.quote}</b>
      </div> : <label className="input-row">
        <span>{t("委托价格", "Limit price")}</span>
        <input inputMode="decimal" value={limit} onChange={e => setLimit(e.target.value.trim())} maxLength={16} />
        <span>{m.quote}</span>
      </label>}
      <label className="input-row">
        <span>{t("数量", "Quantity")}</span>
        <input inputMode="decimal" maxLength={16} value={qty} placeholder="0.00"
          onChange={e => setQty(e.target.value.trim())} aria-invalid={!!(attempt && invalid)} />
        <span>{m.base}</span>
      </label>
      <div className="percentages">{[25, 50, 75, 100].map(percent =>
        <button type="button" key={percent} onClick={() => {
          setQty(calc.sizeFor(available, percent)); setAttempt(true);
        }}>{percent}%</button>)}</div>
      <dl className="estimate">
        {calc.crossing && <div><dt>{t("预计成交价", "Est. fill")}</dt>
          <dd>{fmt(calc.price.toFixed(), m.precision)} {m.quote}</dd></div>}
        <div><dt>{t("名义价值", "Notional")}</dt><dd>{amount(calc.notional.toFixed())} USDT</dd></div>
        {product === "futures" && <div><dt>{t("初始保证金", "Initial margin")}</dt><dd>{amount(calc.margin.toFixed())} USDT</dd></div>}
        {product === "futures" && liquidation !== undefined && <div><dt>{t("预计强平价", "Est. liquidation")}</dt>
          <dd>{liquidation === null ? "—" : amount(liquidation) + " " + m.quote}</dd></div>}
        {!options && <div><dt>{t("预计手续费", "Est. fee")}</dt><dd>{amount(calc.fee.toFixed())} USDT</dd></div>}
        <div><dt>{options ? t("预计权利金", "Est. premium") : calc.selling ? t("预计到账", "Est. proceeds") : t("预计占用", "Est. required")}</dt>
          <dd>{amount(calc.cash.toFixed())} USDT</dd></div>
      </dl>
      {attempt && invalid && <div className="down ticket-error" role="alert">{invalid}</div>}
      <button type="submit" disabled={disabled} className={"place " + (positive ? "long" : "short")}>
        {checking ? t("结果待核对", "Check pending result") : busy ? t("正在提交…", "Submitting…") :
          t("模拟", "Practice ") + (positive ? labelUp : labelDown) + " " + m.base}
      </button>
      <p className="ticket-hint"><IconInfoCircle size={15} />
        {spot ? t("可成交时按最优对手价撮合。挂单会冻结练习金或持仓。",
          "Orders fill at the best opposite quote when possible. Resting limits reserve cash or holdings.")
          : options ? t("模拟欧式期权，到期自动结算，最多损失权利金。练习费率不代表市场定价。",
            "European practice options settle at expiry. The preset premium is the maximum loss.")
          : t("每笔逐仓，触及强平价自动平仓。不计资金费，杠杆会放大损益。",
            "Each isolated position liquidates at its threshold. No funding. Leverage magnifies gains and losses.")}
      </p>
    </fieldset>
  </form>;
}

export default function OrderTicket(props: TicketProps) {
  const { product, market } = props;
  const t = useT();
  const { pathname, search } = useLocation();
  const { signedIn, portfolio, refresh, walletFailed } = useExchange();
  const [points, setPoints] = useState(false);
  const options = product === "options";
  const state = { from: pathname + search };
  return <section className="order-ticket panel" id="order" tabIndex={-1}>
    {!market.open && <div className="closed-banner"><IconClockPause size={17} />
      {options ? t("周末休市，可切换至加密货币。", "Weekend break. Crypto is open.")
        : t("周末休市，仅可卖出现货或平仓。", "Weekend break. Sales and closes only.")}</div>}
    {options ? <div className="category-tabs option-tabs">
      <button aria-pressed={!points} onClick={() => setPoints(false)}>{t("选项", "At the money")}</button>
      <button aria-pressed={points} onClick={() => setPoints(true)}>{t("点", "Points")}</button>
    </div> : signedIn && <h3>{t(...productLabel[product])}<span>{t("模拟交易", "Paper trading")}</span></h3>}
    {options && points && <p className="points-help">{t("向看涨或看跌方向偏移行权价，每点为一个最小价格单位。",
      "Move the strike up for calls or down for puts. One point equals one tick.")}</p>}
    {!signedIn ? <div className="login-prompt">
      <p>{t("登录后即可进行模拟交易", "Log in to practice trading")}</p>
      <Link className="primary" state={state} to="/login">{t("登录", "Log in")}</Link>
      <Link className="gold" state={state} to="/register">{t("没有账户？立即注册", "New here? Sign up")}</Link>
    </div> : portfolio ? <OrderForm {...props} wallet={portfolio} points={points} />
      : <Loading retry={walletFailed ? refresh : undefined} />}
  </section>;
}
