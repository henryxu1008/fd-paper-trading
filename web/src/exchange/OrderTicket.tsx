import { useEffect, useId, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { IconClockPause, IconInfoCircle } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { useHotkeys } from "react-hotkeys-hook";
import { fitTier, highLeverage, projectedCross } from "./marginPreview";
import { OptionPayoff } from "./OptionPayoff";
import { ContractControls, percent } from "./ContractRisk";
import { ProtectionFields, protectionError } from "./Protection";
import { SpotControls, SpotHint } from "./SpotControls";
import { executionError, instructions, standard } from "./spotExecution";
import { directions, ticketSide } from "./routes";
import { useExchange } from "./data";
import { amount, fmt, period } from "./format";
import { useT, productLabel } from "./language";
import { estimate, liquidationLevel, marketAllows, riskTier, validAmount } from "./estimate";
import { currentQuote } from "./marketSnapshot";
import { Loading } from "./ui";
import { Preview, SellReservation, SwipeRail, type Prepared } from "./SwipePreview";
import { useDeviceSetting } from "./device";
import { mobileText } from "./locales/mobile";
import { workspaceText } from "./locales/workspace";
import { shortcutBlocked, type ChartDraft } from "./ticketDraft";
import { GuestTicket } from "./GuestTicket";
import { FirstTrade } from "./FirstTrade";
import { TimedOptions } from "./TimedOptions";
import { useTrial } from "./TrialProvider";
import { disciplineText } from "./locales/discipline";
import type { Block } from "./disciplineState";
import type { MarginMode, Market, Portfolio, PositionMode, Product, Protection, Snapshot } from "./types";

type TicketProps = {
  accountSwitch?: ReactNode;
  draftRevision?: number;
  blocked?: Block;
  verifying?: boolean;
  retryRules?: () => void;
  chartDraft?: ChartDraft;
  market: Market;
  snapshot: Snapshot;
} & (
  | { product: Product; limit: string | undefined; setLimit: (v?: string) => void; quickAmounts?: never }
  | { product: "spot"; quickAmounts: readonly string[]; limit?: never; setLimit?: never }
);

function OrderForm({ product, market: m, snapshot, limit, setLimit, quickAmounts, chartDraft, wallet, points, positive, blocked, verifying, retryRules, simple, setSimple }: TicketProps & {
  wallet: Portfolio;
  simple: boolean;
  setSimple: (simple: boolean) => void;
  points: boolean;
  positive: boolean;
}) {
  const t = useT();
  const { run, stale, unavailable, busy, checking, syncingAccount } = useExchange();
  const navigate = useNavigate();
  const { search, hash } = useLocation();
  const [input, setQty] = useState("");
  const compact = product === "spot" && !!quickAmounts;
  const [byCash, setByCash] = useState(simple || (compact && positive));
  const [trigger, setTrigger] = useState(chartDraft?.mode === "stop" ? chartDraft.price : undefined);
  const [quick, setQuick] = useState(!!chartDraft);
  const [rejected, setRejected] = useState(false);
  const [bracket, setBracket] = useState(false);
  const [protect, setProtect] = useState(false);
  const [risk, setRisk] = useState<Protection>({});
  const [leverage, setLeverage] = useState(5);
  const [marginChoice, setMargin] = useState<MarginMode>("isolated");
  const [positionChoice, setPosition] = useState<PositionMode>("hedge");
  const [duration, setDuration] = useState(300);
  const [offset, setOffset] = useState("10");
  const [attempt, setAttempt] = useState(false);
  const [draft, setDraft] = useState(standard);
  const [swipe] = useDeviceSetting(wallet.user.id, "swipe");
  const [preview, setPreview] = useState<Prepared>();
  const receipt = syncingAccount?.order;
  const syncingOrder = receipt?.execution?.symbol === m.symbol && receipt.execution.product === product ? receipt : undefined;
  const { rules } = snapshot;
  const spot = product === "spot";
  const futures = product === "futures";
  const options = product === "options";
  const spotExit = spot && !positive && protect;
  useEffect(() => {
    if (spot && limit !== undefined) setProtect(false);
  }, [spot, limit]);
  const conditional = trigger !== undefined && !spotExit;
  const oco = spot && bracket && conditional && limit !== undefined;
  const policy = spot && !conditional && !spotExit ? instructions(draft, limit !== undefined) : undefined;
  const contracts = futures ? wallet.active.filter(r => r.symbol === m.symbol && r.product === product) : [];
  const margin = contracts[0]?.margin_mode ?? marginChoice;
  const position = contracts[0]?.position_mode ?? positionChoice;
  const labelUp = spot ? t("买入", "Buy") : options ? t("看涨", "Call") : t("开多", "Long");
  const labelDown = spot ? t("卖出", "Sell") : options ? t("看跌", "Put") : t("开空", "Short");
  const ticks = points && /^\d{1,3}$/.test(offset) ? Number(offset) : 0;
  const validTicks = !points || ticks >= 1 && ticks <= 100;
  // OCO buys reserve the higher stop-side amount for both legs.
  const settings = { product, market: m, positive, leverage, limit: spotExit || (oco && positive) ? undefined : limit,
    stop: conditional ? trigger : undefined, duration, rules, offset: ticks, execution: policy, protectiveSell: spotExit,
    levels: options ? undefined : positive ? snapshot.detail?.book.asks : snapshot.detail?.book.bids };
  const cashMode = byCash && (!spot || positive);
  const high = futures && leverage >= highLeverage;
  const sizeInput = cashMode ? input : undefined;
  // Keep an ordinary market preview open at its reviewed size between ticks.
  // Premium caps and high leverage must instead reprice before confirmation.
  const qty = !cashMode ? input : preview && !high && !options ? preview.command.order.quantity :
    validAmount(input) ? estimate(settings, "").sizeFor(input, 100, !compact && !options) : "";
  const calc = estimate(settings, qty);
  const capped = cashMode && validAmount(input) && calc.depthLimit != null &&
    calc.filled.eq(calc.depthLimit) && (spot ? calc.notional : calc.margin).lt(input);
  const exposure = wallet.risk?.exposure[m.symbol] ?? "0";
  const projected = calc.riskNotional.plus(exposure);
  const tier = riskTier(rules, projected);
  const highest = Math.max(leverage, ...contracts.map(r => r.leverage ?? 0));
  const exceedsTier = futures && !!rules.risk_tiers && (!tier || highest > tier.max_leverage);
  const cross = futures && margin === "cross";
  const cash = wallet.risk?.spendable ?? wallet.available;
  const ratio = cross && tier && wallet.risk && !exceedsTier ? projectedCross(wallet.risk, settings, calc, qty, tier) : undefined;
  const maximum = exceedsTier ? fitTier(settings, qty, exposure, highest, cash) : "";
  const dynamic = cross && wallet.active.some(r => r.margin_mode === "cross" && r.status === "ACTIVE");
  const liquidation = !futures || dynamic ? undefined : tier ?
    liquidationLevel(calc.price, positive, leverage, tier.maintenance_rate, cross ? {
      balance: new Decimal(wallet.available).minus(calc.fee),
      quantity: calc.pending ? new Decimal(qty) : calc.filled, fx: m.quote_per_usdt,
    } : undefined) : !rules.risk_tiers ? snapshot.detail?.liquidation?.[positive ? "LONG" : "SHORT"][leverage] : undefined;
  const available = calc.selling ? wallet.holdings.find(h => h.symbol === m.symbol)?.available ?? "0" : cash;
  const restricted = !!(blocked || verifying || retryRules) && !(spot && !positive);
  const disabled = restricted || checking || stale || unavailable || busy || !marketAllows(m, calc.selling);
  const planned = protect && (!spot || !positive);
  const riskError = !planned ? "" : !Object.values(risk).some(Boolean) ? t("请填写至少一个保护条件。", "Enter at least one exit condition.") :
    protectionError(risk, m, spot ? m.price : conditional ? limit ?? trigger! : calc.price.toFixed(), spot || positive, t);
  const policyError = policy && validAmount(qty) && (limit === undefined || validAmount(limit, m.precision))
    ? executionError(policy, draft, calc, qty, limit, m.ask, m.quote_per_usdt, t) : "";
  const contractError = wallet.risk?.stale && !calc.selling ? t("全仓报价已过期，暂停新增资金占用。", "Stale cross prices. New spending is paused.")
    : !futures ? "" : position === "one_way" && contracts.some(r => (r.side === "LONG") !== positive)
    ? t("请先平掉反向仓位并撤销反向委托。", "Close opposite positions and cancel opposite orders first.")
    : rules.risk_tiers && !tier ? t("超出该品种的风险限额。", "Market risk limit exceeded.")
    : tier && highest > tier.max_leverage ?
      t("本次及已有委托和仓位的杠杆均不得超过 ", "All orders and positions must stay within ") + tier.max_leverage + "×" : "";
  const errorId = useId();
  const badStop = conditional && (!validAmount(trigger!, m.precision) ||
    (positive ? Number(trigger) <= Number(m.ask) : Number(trigger) >= Number(m.bid)));
  const badLimit = limit !== undefined && !validAmount(limit, m.precision);
  const badOco = oco && (positive ? Number(limit) >= Number(m.ask) : Number(limit) <= Number(m.bid));
  const invalid = badStop ?
    (positive ? t("触发价应高于卖一价。", "Stop must exceed the ask.") : t("触发价应低于买一价。", "Stop must be below the bid."))
    : badLimit ?
    t("限价必须为正，最多 {digits} 位小数。", "Enter a positive limit with up to {digits} decimal places.")
      .replace("{digits}", String(m.precision))
    : badOco ?
      (positive ? t("OCO 买入限价须低于卖一价。", "OCO buy limit must be below the ask.") :
        t("OCO 卖出限价须高于买一价。", "OCO sell limit must exceed the bid."))
    : !validTicks ? t("请输入 1 至 100 的整数点数。", "Enter 1 to 100 whole ticks.")
    : options && calc.strike.lte(0) ? t("请减少偏移点数，行权价须大于零。", "Reduce the offset. The strike must be positive.")
    : options && cashMode && validAmount(input) && !qty ? t("预算不足以购买最小数量。", "Budget is below the minimum size.")
    : !validAmount(qty) ? t("请输入正数，最多 9 位整数、6 位小数。", "Use a positive quantity with up to 9 whole and 6 decimal digits.")
    : policyError ? policyError
    : !calc.selling && ((policy ? calc.orderValue : calc.notional).lt(1) || (oco && new Decimal(limit).times(qty).lt(m.quote_per_usdt))) ?
      t("委托价值至少为 1 USDT。", "Order value must be at least 1 USDT.")
    : calc.selling && Number(qty) > Number(available) ? t("可卖数量不足。", "Insufficient holdings.")
    : contractError ? contractError
    : !calc.selling && (calc.cash.gt(available) || (cashMode && new Decimal(input).gt(available))) ?
      t("可用余额不足。", "Insufficient account balance.") : riskError;
  const visibleError = attempt ? invalid : contractError;
  const fieldError = (invalid: boolean) => ({
    "aria-invalid": !!(attempt && invalid),
    "aria-describedby": attempt && invalid ? errorId : undefined,
  });
  const choose = (up: boolean) => {
    if (up === positive) return;
    const next = new URLSearchParams(search);
    next.set("side", directions[product][up ? 0 : 1]);
    navigate({ search: next.toString(), hash }, { replace: true });
  };

  function prepare(quoted_at: number, quantity = qty): Prepared["command"] {
    const common = { symbol: m.symbol, quantity, quoted_at };
    const execution = { ...(planned ? risk : {}), ...(conditional ? { stop_price: trigger } : {}),
      ...(limit !== undefined && !spotExit ? { limit_price: limit } : {}) };
    return { action: "place", order:
      product === "spot" ? { ...common, product, side: positive ? "BUY" : "SELL", ...(oco ? { oco: true } : {}), ...policy, ...execution } :
      product === "futures" ? { ...common, product, side: positive ? "LONG" : "SHORT", leverage,
        margin_mode: margin, position_mode: position, ...execution } :
        { ...common, product, side: positive ? "CALL" : "PUT", duration, offset_ticks: ticks,
          ...(cashMode ? { max_premium: input } : {}) } };
  }

  // Keep the original expiry. A user edit or account change discards the
  // review. A quote-driven recalculation offers an explicit refresh instead.
  const needsPreview = compact || swipe || quick || rejected || high || simple;
  const terms = high ? [m.mark_price ?? m.price, calc.price, calc.cash, calc.filled, calc.fee, dynamic, tier?.maintenance_rate,
    ratio?.toFixed(4), liquidation].join("|") : undefined;
  const reviewing = !!preview && needsPreview && !disabled && !checking && !invalid && preview.owner === wallet.user.id &&
    preview.sizeInput === sizeInput &&
    JSON.stringify(prepare(preview.command.order.quoted_at, cashMode ? preview.command.order.quantity : qty)) === JSON.stringify(preview.command);
  useEffect(() => {
    if (!reviewing) setPreview(undefined);
  }, [reviewing]);

  // Only this mounted draft receives the outcome. A timeout hands off to
  // original-order lookup. A rejection keeps every term for a fresh review.
  async function dispatch(command: Prepared["command"]) {
    const outcome = await run(command);
    setRejected(outcome === "rejected");
    if (outcome !== "rejected") {
      setQty("");
      setAttempt(false);
    }
  }

  function openPreview(command: Prepared["command"]) {
    setPreview({ command, sizeInput, owner: wallet.user.id, price: m.mark_price ?? m.price, cash: amount(calc.cash.toFixed()),
      reservedAsset: spotExit ? m.base : undefined, terms, ratio: ratio?.toFixed(4),
      fee: futures ? amount(calc.fee.toFixed()) : undefined, dynamic,
      liquidation: liquidation == null ? liquidation : amount(liquidation) + " " + m.quote,
      strike: options ? fmt(calc.strike.toFixed(), m.precision) + " " + m.quote : undefined });
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    setAttempt(true);
    if (invalid || disabled || checking || preview) return;
    const command = prepare(snapshot.time);
    if (needsPreview || !event) {
      openPreview(command);
    } else await dispatch(command);
  }

  const canQuote = !simple && !compact && !options && !conditional && !spotExit && m.open;
  function quote(price: string) {
    if (!canQuote || disabled || preview || !validAmount(price, m.precision)) return;
    setQuick(true);
    setLimit?.(price);
    document.getElementById("order")?.scrollIntoView({ block: "nearest" });
  }

  useHotkeys("shift+a,shift+b,shift+p", event => {
    if (disabled || checking || preview || shortcutBlocked(event)) return;
    // On small screens the ticket stays mounted behind the chart and book.
    const panel = document.getElementById("order");
    if (!panel || getComputedStyle(panel).display === "none") return;
    if (event.code === "KeyP") {
      setQuick(true);
      void submit();
      return;
    }
    quote(event.code === "KeyB" ? m.bid : m.ask);
  });

  return <form onSubmit={submit}>
    <fieldset disabled={busy}>
      {futures && <div className="input-unit">
        <button type="button" aria-pressed={simple} onClick={() => {
          if (simple) return;
          setSimple(true); setLimit?.(); setTrigger(undefined); setQuick(false); setByCash(true); setQty(""); setAttempt(false);
        }}>{t("简洁", "Simple")}</button>
        <button type="button" aria-pressed={!simple} onClick={() => setSimple(false)}>{t("专业", "Advanced")}</button>
      </div>}
      {simple && <small>{t("按保证金开市价单，提交前核对风险。", "Market entry by margin. Review risk before placing.")}</small>}
      <div className="direction">
        <button type="button" aria-pressed={positive} onClick={() => choose(true)}>{labelUp}</button>
        <button type="button" aria-pressed={!positive} onClick={() => choose(false)}>{labelDown}</button>
      </div>
      {!simple && !options && !compact && <div className="order-kinds order-modes">
        <button type="button" aria-pressed={!spotExit && !conditional && limit === undefined} onClick={() => {
          setQuick(false); setLimit?.(); setTrigger(undefined); setDraft(standard); if (spot) setProtect(false);
        }}>{t("市价单", "Market")}</button>
        <button type="button" aria-pressed={!spotExit && !conditional && limit !== undefined} onClick={() => {
          setLimit?.(limit ?? m.price); setTrigger(undefined); setDraft(standard); if (spot) setProtect(false);
        }}>{t("限价单", "Limit")}</button>
        <button type="button" aria-pressed={conditional && !oco} onClick={() => {
          setLimit?.(); setTrigger(""); setBracket(false); setDraft(standard); if (spot) setProtect(false);
        }}>{t("条件单", "Stop")}</button>
        {spot && <button type="button" aria-pressed={oco} onClick={() => {
          setProtect(false); setBracket(true); setTrigger(""); setLimit?.(limit ?? ""); setDraft(standard);
        }}>OCO</button>}
        {spot && !positive && <button type="button" aria-pressed={spotExit} onClick={() => {
          setLimit?.(); setTrigger(undefined); setProtect(true); setDraft(standard);
        }}>{t("止盈止损", "TP / SL")}</button>}
      </div>}
      {canQuote && <div className="best-prices">
        <button type="button" aria-keyshortcuts="Shift+B" disabled={disabled || !validAmount(m.bid, m.precision)}
          onClick={() => quote(m.bid)}>{t("买一", "Bid")} <b className="up">{fmt(m.bid, m.precision)}</b></button>
        <button type="button" aria-keyshortcuts="Shift+A" disabled={disabled || !validAmount(m.ask, m.precision)}
          onClick={() => quote(m.ask)}>{t("卖一", "Ask")} <b className="down">{fmt(m.ask, m.precision)}</b></button>
      </div>}
      {!compact && policy && <SpotControls draft={draft} change={setDraft} limit={limit !== undefined} base={m.base} />}
      {conditional && <>
        <label className="input-row"><span>{t("触发价格", "Stop price")}</span>
          <input inputMode="decimal" maxLength={16} {...fieldError(badStop)} value={trigger} onChange={e => setTrigger(e.target.value.trim())} />
          <span>{m.quote}</span></label>
        {!oco && <label className="form-row">{t("触发后执行", "On trigger")}
          <select value={limit === undefined ? "market" : "limit"} onChange={e => setLimit?.(e.target.value === "market" ? undefined : trigger || m.price)}>
            <option value="market">{t("市价单", "Market")}</option><option value="limit">{t("限价单", "Limit")}</option>
          </select>
        </label>}
      </>}
      {futures && <ContractControls simple={simple} margin={margin} position={position} leverage={leverage}
        locked={!!contracts.length} onLeverage={setLeverage} onMargin={setMargin} onPosition={setPosition}
        market={m} rules={rules} positive={positive} price={calc.price.toFixed(m.precision)} time={snapshot.time}
        quantity={qty} balance={wallet.available} projected={projected} exposure={exposure} />}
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
        <span>{calc.selling ? t("可卖", "Available to sell") : t("可用余额", "Available")}</span>
        <Link to="/wallet">{amount(available)} {calc.selling ? m.base : "USDT"}</Link>
      </div>
      {!compact && !spotExit && (limit === undefined ? <div className="form-row">
        <span>{options ? t("预计行权价", "Est. strike") : t("预计成交价", "Est. fill")}</span>
        <b>{validTicks && !calc.rejected ? fmt((options ? calc.strike : calc.price).toFixed(), m.precision) : "—"} {m.quote}</b>
      </div> : <label className="input-row">
        <span>{t("委托价格", "Limit price")}</span>
        <input inputMode="decimal" {...fieldError(!badStop && (badLimit || badOco))} value={limit} onChange={e => setLimit?.(e.target.value.trim())} maxLength={16} />
        <span>{m.quote}</span>
      </label>)}
      {oco && <small className="ticket-hint">{positive ?
        t("限价买入与触发市价买入二选一，限价首次成交或触发市价单后，另一侧失效。按触发价预留资金，跳价时余额不足会撤单。",
          "The first limit fill or stop-market trigger cancels the other buy leg. Cash is reserved at the stop. A gap beyond available funds cancels the order.") :
        t("限价卖出与触发市价卖出共用一份持仓，限价首次成交或触发市价单后，另一侧失效。下方按限价估算。",
          "A limit sell and stop-market sell share one reservation. The first limit fill or stop trigger cancels the other leg. Estimates use the limit.")}</small>}
      {!simple && !compact && (positive || !spot) && <div className="input-unit">
        <button type="button" aria-pressed={!cashMode} onClick={() => { setByCash(false); setQty(""); }}>{t("按数量", "Quantity")}</button>
        <button type="button" aria-pressed={cashMode} onClick={() => { setByCash(true); setQty(""); }}>
          {spot ? t("按金额", "Amount") : options ? t("按权利金", "Premium budget") : t("按保证金", "Margin")}</button>
      </div>}
      <label className="input-row">
        <span>{!cashMode ? t("数量", "Quantity") : options ? t("权利金预算", "Max premium") : compact ? t("含费预算", "Budget incl. fee") : spot ? t("金额", "Amount") : t("保证金", "Margin")}</span>
        <input inputMode="decimal" maxLength={16} value={input} placeholder="0.00"
          onChange={e => setQty(e.target.value.trim())} {...fieldError(!badStop && !badLimit && !badOco && validTicks && !validAmount(qty))} />
        <span>{cashMode ? "USDT" : m.base}</span>
      </label>
      {compact && positive ? <div className="percentages quick-amounts">{quickAmounts.map(value =>
        <button key={value} type="button" aria-pressed={value === input} onClick={() => {
          setQty(value);
          setAttempt(true);
        }}>{value}</button>)}</div> :
      <div className="percentages">{[25, 50, 75, 100].map(percent =>
        <button type="button" key={percent} onClick={() => {
          const size = calc.sizeFor(available, percent);
          const value = estimate(settings, size);
          setQty(cashMode ? (options ? new Decimal(available).times(percent).div(100) :
            spot ? value.notional : value.margin).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed() : size);
          setAttempt(true);
        }}>{percent}%</button>)}</div>}
      {product === "futures" && <label className="risk-check">
        <input type="checkbox" checked={protect} onChange={e => setProtect(e.target.checked)} />
        {t("止盈止损", "Take profit / Stop loss")}
      </label>}
      {planned && <ProtectionFields market={m} risk={risk} setRisk={setRisk} />}
      {spotExit ? <dl className="estimate"><SellReservation quantity={validAmount(qty) ? qty : ""} asset={m.base} /></dl> :
      <dl className="estimate">
        {cashMode && <div><dt>{t("预计数量", "Est. size")}</dt><dd>{amount(qty)} {m.base}</dd></div>}
        {!policyError && (policy?.twap_slices || policy?.display_quantity) && calc.visible.gt(0) &&
          <div><dt>{t("首笔释放量", "First slice")}</dt><dd>{amount(calc.visible.toFixed())} {m.base}</dd></div>}
        {!conditional && calc.left.gt(0) && <div><dt>{calc.rejected ?
          t("预计整单拒绝", "Est. rejected") : calc.pending ? t("预计挂单", "Est. resting") : t("余量取消", "Unfilled · IOC")}</dt>
          <dd>{amount(calc.left.toFixed())} {m.base}</dd></div>}
        {calc.crossing && calc.filled.gt(0) && <div><dt>{t("预计成交价", "Est. fill")}</dt>
          <dd>{fmt(calc.price.toFixed(), m.precision)} {m.quote}</dd></div>}
        {!compact && <div><dt>{t("名义价值", "Notional")}</dt><dd>{amount(calc.notional.toFixed())} USDT</dd></div>}
        {futures && !calc.riskNotional.eq(calc.notional) && <div><dt>{t("风险计档金额", "Risk tier basis")}</dt>
          <dd>{amount(calc.riskNotional.toFixed())} USDT</dd></div>}
        {product === "futures" && <div><dt>{t("初始保证金", "Initial margin")}</dt><dd>{amount(calc.margin.toFixed())} USDT</dd></div>}
        {futures && tier && <div><dt>{t("维持保证金率", "Maintenance rate")}</dt><dd>{percent(tier.maintenance_rate)}</dd></div>}
        {dynamic && <div><dt>{t("预计强平价", "Est. liquidation")}</dt><dd>{t("随全仓风险变化", "Varies with cross risk")}</dd></div>}
        {product === "futures" && liquidation !== undefined && <div><dt>{t("预计强平价", "Est. liquidation")}</dt>
          <dd>{liquidation === null ? "—" : amount(liquidation) + " " + m.quote}</dd></div>}
        {!options && <div><dt>{t("预计手续费", "Est. fee")}</dt><dd>{amount(calc.fee.toFixed())} USDT</dd></div>}
        <div><dt>{options ? t("预计权利金", "Est. premium") : calc.selling ? t("预计到账", "Est. proceeds") : t("预计占用", "Est. required")}</dt>
          <dd>{amount(calc.cash.toFixed())} USDT</dd></div>
      </dl>}
      {high && <p className="ticket-hint gold">{t("高杠杆会放大亏损，请核对强平风险。", "High leverage amplifies losses. Review liquidation risk.")}</p>}
      {ratio && <div className="form-row">
        <span>{t("全仓风险率 · 假设成交后", "Cross risk · if filled")}</span>
        <b className={ratio.gte(80) ? "down" : ""}>{fmt(wallet.risk?.cross_ratio ?? "0", 4, true)}% → {fmt(ratio.toFixed(), 4, true)}%</b>
      </div>}
      {maximum && <button type="button" className="text-action" onClick={() => {
        setSimple(false); setByCash(false); setQty(maximum); setQuick(true); setAttempt(true);
      }}>{t("按限额调整至", "Resize to limit")} {maximum} {m.base}</button>}
      {options && validTicks && calc.strike.gt(0) && <OptionPayoff market={m} call={positive}
        strike={calc.strike} quantity={calc.filled} premium={calc.premium} expires={snapshot.time + duration}
        budget={cashMode && validAmount(input) ? input : undefined} />}
      {capped && <p className="ticket-hint">{t("已按盘口可成交数量下调，实际占用以成交为准。", "Size capped at displayed depth. Actual cost depends on fills.")}</p>}
      {visibleError && <div className="down ticket-error" role="alert" id={errorId}>{visibleError}</div>}
      {restricted && retryRules && <p className="ticket-hint" role="alert">
        {t("交易纪律读取失败，暂停新开仓。", "Trading limits unavailable. New exposure paused.")}{" "}
        <button type="button" className="gold" onClick={retryRules}>{t("重新检查", "Check again")}</button>
      </p>}
      {restricted && blocked && <p className="ticket-hint" role="status">
        <span className="down">{disciplineText(t)(blocked)}</span>{" "}
        <Link className="gold" to="/discipline">{disciplineText(t)("title")} →</Link>
      </p>}
      {swipe && <SwipeRail disabled={disabled} open={() => void submit()} />}
      {quick && <p className="ticket-hint">{workspaceText(t)("hint")}</p>}
      <button type="submit" disabled={disabled} className={"place " + (positive ? "long" : "short")}>
        {checking ? t("结果待核对", "Check pending result") : syncingAccount ? t("正在同步账户…", "Syncing account…") :
          busy ? t("正在提交…", "Submitting…") :
          restricted && verifying ? t("正在核对交易纪律…", "Checking trading limits…") :
          needsPreview ? mobileText(t)("preview") :
          spotExit ? t("提交保护卖单", "Place protective sell") :
          (oco ? "OCO " : "") + (positive ? labelUp : labelDown) + " " + m.base}
      </button>
      {syncingOrder && <p className="ticket-hint" role="status">
        {syncingOrder.event === "HOLD" ? t("已挂单", "Order placed") :
          Number(syncingOrder.execution?.remaining) > 0 ? t("部分成交", "Partially filled") : t("已成交", "Filled")}
        <Link className="gold" to={"/orders?order_id=" + encodeURIComponent(syncingOrder.id)}>{t("订单详情", "Order details")}</Link>
      </p>}
      {reviewing && preview && <Preview key={preview.command.order.quoted_at} value={preview} now={snapshot.time}
        refresh={terms !== preview.terms || qty !== preview.command.order.quantity
          ? () => openPreview(prepare(snapshot.time)) : undefined}
        close={() => setPreview(undefined)} confirm={() => {
          setPreview(undefined);
          void dispatch(preview.command);
        }} />}
      <p className="ticket-hint"><IconInfoCircle size={15} />
        {compact ? t("按预览数量提交市价单，实际金额随成交价变化。", "Market orders use the reviewed quantity. The actual amount depends on fills.") :
          spotExit ? mobileText(t)("protective") : policy ? <SpotHint draft={draft} limit={limit !== undefined} /> : spot ? t("逐档撮合。市价余量取消，挂单冻结资金或持仓。", "Depth fills. Market remainders cancel. Resting orders reserve funds or holdings.")
          : options ? t("欧式期权到期自动结算，最多损失权利金。站内费率不代表市场定价。",
            "European options settle at expiry. The preset premium is the maximum loss.")
          : t("资金费率动态变化，正值多付空收，负值空付多收。限价单预留保证金和手续费。",
            "Funding rates vary. Longs pay when positive and shorts pay when negative. Limits reserve margin and fees.")}
      </p>
    </fieldset>
  </form>;
}

export default function OrderTicket(props: TicketProps) {
  const { product, market } = props;
  const t = useT();
  const { search, hash } = useLocation();
  const side = ticketSide(product, search);
  const { signedIn, portfolio, refresh, walletFailed, stale } = useExchange();
  const trial = useTrial();
  const [points, setPoints] = useState(false);
  const [simple, setSimple] = useState(false);
  useEffect(() => { if (props.chartDraft) setSimple(false); }, [props.chartDraft]);
  const options = product === "options";
  if (options && trial !== false) return <section className="order-ticket panel" id="order" tabIndex={-1}>
    {trial === undefined ? <Loading /> : <TimedOptions key={`${market.symbol}:${portfolio?.user.id ?? "guest"}:${portfolio?.reset_at ?? 0}`}
      market={market} snapshot={props.snapshot} wallet={signedIn ? portfolio ?? undefined : undefined}
      blocked={props.blocked} verifying={props.verifying} retryRules={props.retryRules} />}
  </section>;
  return <section className="order-ticket panel" id="order" tabIndex={-1}>
    {!currentQuote(market) && <div className="closed-banner"><IconClockPause size={17} />
      {market.source ? t("无有效报价，暂停撮合，可撤单。", "No current quote. Fills paused. Cancellation available.")
        : options ? t("周末休市，可切换至加密货币。", "Weekend break. Crypto is open.")
        : t("周末休市，仅可卖出现货或平仓。", "Weekend break. Sales and closes only.")}</div>}
    {props.accountSwitch && <div className="order-identity">
      <h3>{t(...productLabel[product])}</h3>
      {props.accountSwitch}
    </div>}
    {options ? <div className="category-tabs option-tabs">
      <button aria-pressed={!points} onClick={() => setPoints(false)}>{t("平值", "At the money")}</button>
      <button aria-pressed={points} onClick={() => setPoints(true)}>{t("行权价偏移", "Strike offset")}</button>
    </div> : signedIn && !props.accountSwitch && !props.quickAmounts && <h3>{t(...productLabel[product])}</h3>}
    {options && points && <p className="points-help">{t("向看涨或看跌方向偏移行权价，每点为一个最小价格单位。",
      "Move the strike up for calls or down for puts. One point equals one tick.")}</p>}
    {signedIn && product === "spot" && !props.quickAmounts && <FirstTrade market={market} />}
    {!signedIn ? <GuestTicket product={product} market={market} snapshot={props.snapshot} stale={stale} points={points} /> : !market.observed_at ? null : portfolio ? <OrderForm key={[portfolio.user.id, portfolio.reset_at, product, market.symbol, side, hash, props.draftRevision].join(":")}
      {...props} wallet={portfolio} simple={simple && product === "futures"} setSimple={setSimple} points={points} positive={side === directions[product][0]} />
      : <Loading retry={walletFailed ? refresh : undefined} />}
    {signedIn && <p className="ticket-hint">{t("练习账户 · 委托仅在站内撮合", "Practice account · Orders fill only within this site")}</p>}
  </section>;
}
