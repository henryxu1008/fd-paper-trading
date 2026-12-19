import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { IconClockPause, IconInfoCircle } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { ProtectionFields, protectionError } from "./Protection";
import { useExchange } from "./data";
import { amount, fmt, period } from "./format";
import { useT, productLabel } from "./language";
import { estimate, validAmount } from "./estimate";
import { Loading } from "./ui";
import type { Action, Market, Portfolio, Product, Protection, Snapshot } from "./types";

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
  const [input, setQty] = useState("");
  const [byCash, setByCash] = useState(false);
  const [trigger, setTrigger] = useState<string>();
  const [protect, setProtect] = useState(false);
  const [risk, setRisk] = useState<Protection>({});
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
  const spotExit = spot && !positive && protect;
  useEffect(() => {
    if (spot && limit !== undefined) setProtect(false);
  }, [spot, limit]);
  const conditional = trigger !== undefined && !spotExit;
  const labelUp = spot ? t("买入", "Buy") : options ? t("看涨", "Call") : t("开多", "Long");
  const labelDown = spot ? t("卖出", "Sell") : options ? t("看跌", "Put") : t("开空", "Short");
  const ticks = points && /^\d{1,3}$/.test(offset) ? Number(offset) : 0;
  const validTicks = !points || ticks >= 1 && ticks <= 100;
  const settings = { product, market: m, positive, leverage, limit: spotExit ? undefined : limit,
    stop: conditional ? trigger : undefined, duration, rules, offset: ticks,
    levels: options ? undefined : positive ? snapshot.detail?.book.asks : snapshot.detail?.book.bids };
  const cashMode = byCash && !options && (!spot || positive);
  const qty = !cashMode ? input : validAmount(input) ? estimate(settings, "").sizeFor(input, 100, true) : "";
  const calc = estimate(settings, qty);
  const depth = settings.levels;
  const capped = cashMode && !conditional && limit === undefined && validAmount(input) && !!depth?.length &&
    calc.filled.eq(depth[depth.length - 1].total) && (spot ? calc.notional : calc.margin).lt(input);
  const edge = positive ? leverage === 1 ? null : calc.price.times(leverage - 1).div(leverage * 0.995) :
    calc.price.times(leverage + 1).div(leverage * 1.005);
  const liquidation = (limit !== undefined || conditional || calc.price.toNumber() !== Number(positive ? m.ask : m.bid))
    ? edge?.toFixed(8) ?? null : snapshot.detail?.liquidation?.[positive ? "LONG" : "SHORT"][leverage];
  const available = calc.selling ? wallet.holdings.find(h => h.symbol === m.symbol)?.available ?? "0" : wallet.available;
  const disabled = stale || unavailable || busy || (!m.open && (!calc.selling || !!m.source));
  const planned = protect && (!spot || !positive);
  const riskError = !planned ? "" : !Object.values(risk).some(Boolean) ? t("请填写至少一个保护条件。", "Enter at least one exit condition.") :
    protectionError(risk, m, spot ? m.price : conditional ? limit ?? trigger! : calc.price.toFixed(), spot || positive, t);
  const invalid = conditional && (!validAmount(trigger!, m.precision) ||
    (positive ? Number(trigger) <= Number(m.ask) : Number(trigger) >= Number(m.bid))) ?
    (positive ? t("触发价应高于卖一价。", "Stop must exceed the ask.") : t("触发价应低于买一价。", "Stop must be below the bid."))
    : limit !== undefined && !validAmount(limit, m.precision) ?
    t("限价必须为正，最多 {digits} 位小数。", "Enter a positive limit with up to {digits} decimal places.")
      .replace("{digits}", String(m.precision))
    : !validTicks ? t("请输入 1 至 100 的整数点数。", "Enter 1 to 100 whole ticks.")
    : !validAmount(qty) ? t("请输入正数，最多 9 位整数、6 位小数。", "Use a positive quantity with up to 9 whole and 6 decimal digits.")
    : !calc.selling && calc.notional.lt(1) ? t("委托价值至少为 1 USDT。", "Order value must be at least 1 USDT.")
    : calc.selling && Number(qty) > Number(available) ? t("可卖数量不足。", "Insufficient holdings.")
    : !calc.selling && (calc.cash.gt(available) || (cashMode && new Decimal(input).gt(available))) ?
      t("可用练习金不足。", "Insufficient practice funds.") : riskError;
  const choose = (up: boolean) => {
    const next = new URLSearchParams(params);
    next.set("side", spot ? up ? "buy" : "sell" : options ? up ? "call" : "put" : up ? "long" : "short");
    setParams(next, { replace: true });
    setProtect(false);
    setRisk({});
    setTrigger(undefined);
    setByCash(false);
    setAttempt(false);
    setQty("");
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    setAttempt(true);
    if (invalid || disabled) return;
    const common = { symbol: m.symbol, quantity: qty, quoted_at: snapshot.time };
    const execution = { ...(planned ? risk : {}), ...(conditional ? { stop_price: trigger } : {}),
      ...(limit !== undefined && !spotExit ? { limit_price: limit } : {}) };
    const command: Action = { action: "place", order:
      product === "spot" ? { ...common, product, side: positive ? "BUY" : "SELL", limit_price: undefined, ...execution } :
      product === "futures" ? { ...common, product, side: positive ? "LONG" : "SHORT", leverage, ...execution } :
        { ...common, product, side: positive ? "CALL" : "PUT", duration, offset_ticks: ticks } };
    await run(command);
  }

  return <form onSubmit={submit}>
    <fieldset disabled={busy}>
      <div className="direction">
        <button type="button" aria-pressed={positive} onClick={() => choose(true)}>{labelUp}</button>
        <button type="button" aria-pressed={!positive} onClick={() => choose(false)}>{labelDown}</button>
      </div>
      {!options && <div className="order-kinds order-modes">
        <button type="button" aria-pressed={!spotExit && !conditional && limit === undefined} onClick={() => {
          setLimit(); setTrigger(undefined); if (spot) setProtect(false);
        }}>{t("市价单", "Market")}</button>
        <button type="button" aria-pressed={!spotExit && !conditional && limit !== undefined} onClick={() => {
          setLimit(limit ?? m.price); setTrigger(undefined); if (spot) setProtect(false);
        }}>{t("限价单", "Limit")}</button>
        <button type="button" aria-pressed={conditional} onClick={() => {
          setLimit(); setTrigger(""); if (spot) setProtect(false);
        }}>{t("条件单", "Stop")}</button>
        {spot && !positive && <button type="button" aria-pressed={spotExit} onClick={() => {
          setLimit(); setTrigger(undefined); setProtect(true);
        }}>{t("止盈止损", "TP / SL")}</button>}
      </div>}
      {conditional && <>
        <label className="input-row"><span>{t("触发价格", "Stop price")}</span>
          <input inputMode="decimal" maxLength={16} value={trigger} onChange={e => setTrigger(e.target.value.trim())} />
          <span>{m.quote}</span></label>
        <label className="form-row">{t("触发后执行", "On trigger")}
          <select value={limit === undefined ? "market" : "limit"} onChange={e => setLimit(e.target.value === "market" ? undefined : trigger || m.price)}>
            <option value="market">{t("市价单", "Market")}</option><option value="limit">{t("限价单", "Limit")}</option>
          </select>
        </label>
      </>}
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
      {!spotExit && (limit === undefined ? <div className="form-row">
        <span>{options ? t("预计行权价", "Est. strike") : t("预计成交价", "Est. fill")}</span>
        <b>{validTicks ? fmt((options ? calc.strike : calc.price).toFixed(), m.precision) : "—"} {m.quote}</b>
      </div> : <label className="input-row">
        <span>{t("委托价格", "Limit price")}</span>
        <input inputMode="decimal" value={limit} onChange={e => setLimit(e.target.value.trim())} maxLength={16} />
        <span>{m.quote}</span>
      </label>)}
      {!options && (positive || !spot) && <div className="input-unit">
        <button type="button" aria-pressed={!cashMode} onClick={() => { setByCash(false); setQty(""); }}>{t("按数量", "Quantity")}</button>
        <button type="button" aria-pressed={cashMode} onClick={() => { setByCash(true); setQty(""); }}>
          {spot ? t("按金额", "Amount") : t("按保证金", "Margin")}</button>
      </div>}
      <label className="input-row">
        <span>{!cashMode ? t("数量", "Quantity") : spot ? t("金额", "Amount") : t("保证金", "Margin")}</span>
        <input inputMode="decimal" maxLength={16} value={input} placeholder="0.00"
          onChange={e => setQty(e.target.value.trim())} aria-invalid={!!(attempt && invalid)} />
        <span>{cashMode ? "USDT" : m.base}</span>
      </label>
      <div className="percentages">{[25, 50, 75, 100].map(percent =>
        <button type="button" key={percent} onClick={() => {
          const size = calc.sizeFor(available, percent);
          const value = estimate(settings, size);
          setQty(cashMode ? (spot ? value.notional : value.margin).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed() : size);
          setAttempt(true);
        }}>{percent}%</button>)}</div>
      {product === "futures" && <label className="risk-check">
        <input type="checkbox" checked={protect} onChange={e => setProtect(e.target.checked)} />
        {t("止盈止损", "Take profit / Stop loss")}
      </label>}
      {planned && <ProtectionFields market={m} risk={risk} setRisk={setRisk} />}
      <dl className="estimate">
        {cashMode && <div><dt>{t("预计数量", "Est. size")}</dt><dd>{amount(qty)} {m.base}</dd></div>}
        {!spotExit && !conditional && calc.left.gt(0) && <div><dt>{calc.pending ? t("预计挂单", "Est. resting") : t("余量取消", "Unfilled · IOC")}</dt>
          <dd>{amount(calc.left.toFixed())} {m.base}</dd></div>}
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
      {capped && <p className="ticket-hint">{t("已按盘口可成交数量下调，实际占用以成交为准。", "Size capped at displayed depth. Actual cost depends on fills.")}</p>}
      {attempt && invalid && <div className="down ticket-error" role="alert">{invalid}</div>}
      <button type="submit" disabled={disabled} className={"place " + (positive ? "long" : "short")}>
        {checking ? t("结果待核对", "Check pending result") : busy ? t("正在提交…", "Submitting…") :
          spotExit ? t("提交保护卖单", "Place protective sell") : t("模拟", "Practice ") + (positive ? labelUp : labelDown) + " " + m.base}
      </button>
      <p className="ticket-hint"><IconInfoCircle size={15} />
        {spot ? t("逐档撮合。市价余量取消，挂单冻结资金或持仓。", "Depth fills. Market remainders cancel. Resting orders reserve funds or holdings.")
          : options ? t("模拟欧式期权，到期自动结算，最多损失权利金。练习费率不代表市场定价。",
            "European practice options settle at expiry. The preset premium is the maximum loss.")
          : t("逐仓，触价强平。每 8 小时收付模拟资金费 0.01%，多付空收。限价单预留保证金和手续费。",
            "Isolated margin. Longs pay shorts 0.01% every 8h. Limits reserve margin and fees.")}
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
      {market.source ? t("无有效报价，暂停撮合，可撤单。", "No current quote. Fills paused. Cancellation available.")
        : options ? t("周末休市，可切换至加密货币。", "Weekend break. Crypto is open.")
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
