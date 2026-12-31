import { useState } from "react";
import { createPortal } from "react-dom";
import { IconCalculator, IconLock, IconShieldCheck } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { Dialog } from "./Dialog";
import { amount, fmt, utc } from "./format";
import { estimate, liquidationLevel, riskTier, validAmount } from "./estimate";
import { useT } from "./language";
import type { AccountRisk, MarginMode, Market, PositionMode, RiskTier, Rules } from "./types";
import "./contract-risk.css";

export const percent = (value: string) => amount(new Decimal(value).times(100).toFixed()) + "%";

interface ModeProps {
  margin: MarginMode; leverage: number; position?: PositionMode; rules: Rules; locked?: boolean;
  onMargin: (margin: MarginMode) => void;
  onLeverage: (leverage: number) => void;
  onPosition?: (position: PositionMode) => void;
}

function Modes({ margin, leverage, position, rules, locked, onMargin, onLeverage, onPosition }: ModeProps) {
  const t = useT();
  return <div className="contract-modes">
    <select aria-label={t("保证金模式", "Margin mode")} disabled={locked} value={margin}
      onChange={e => onMargin(e.target.value as MarginMode)}>
      <option value="isolated">{t("逐仓", "Isolated")}</option>
      <option value="cross">{t("全仓", "Cross")}</option>
    </select>
    {onPosition && <select aria-label={t("持仓模式", "Position mode")} disabled={locked} value={position}
      onChange={e => onPosition(e.target.value as PositionMode)}>
      <option value="hedge">{t("双向", "Hedge")}</option>
      <option value="one_way">{t("单向", "One-way")}</option>
    </select>}
    <select aria-label={margin === "cross" ? t("全仓杠杆", "Cross leverage") : t("逐仓杠杆", "Isolated leverage")}
      value={leverage} onChange={e => onLeverage(Number(e.target.value))}>
      {rules.leverages.map(v => <option key={v} value={v}>{v}×</option>)}
    </select>
  </div>;
}

function Limits({ market, tiers, exposure, projected }: {
  market: Market; tiers: RiskTier[]; exposure: string; projected: Decimal;
}) {
  const t = useT();
  const current = tiers.find(tier => projected.lte(tier.limit));
  return <div className="risk-limits">
    <div className="form-row"><span>{market.symbol} · {t("已占用额度", "Used")}</span><b>{amount(exposure)} USDT</b></div>
    <div className="form-row"><span>{t("委托后预计", "Projected total")}</span><b>{amount(projected.toFixed())} USDT</b></div>
    <table>
      <thead><tr>
        <th>{t("名义上限", "Max notional")} (USDT)</th>
        <th>{t("最高杠杆", "Max leverage")}</th>
        <th>{t("维持率", "Maintenance")}</th>
      </tr></thead>
      <tbody>{tiers.map(tier => <tr key={tier.limit} aria-current={tier === current}>
        <td>{amount(tier.limit)}</td><td>{tier.max_leverage}×</td><td>{percent(tier.maintenance_rate)}</td>
      </tr>)}</tbody>
    </table>
    {!current && <strong className="down">{t("超出该品种的风险限额。", "Market risk limit exceeded.")}</strong>}
    <p>{t("按本品种双向持仓和挂单的名义总额分档。跨档时，已有仓位和挂单的杠杆也须符合新上限。已开仓的维持率保持不变。",
      "Both directions and open orders count toward the total. Existing positions and orders must meet the new leverage cap. Open lots keep their original maintenance rate.")}</p>
  </div>;
}

interface Scenario {
  market: Market; rules: Rules; balance: string; quantity: string; price: string;
  positive: boolean; margin: MarginMode; leverage: number;
}

function Calculator(props: Scenario) {
  const t = useT();
  const { market, rules } = props;
  // Snapshot inputs on open. A new quote must not rewrite a scenario in progress.
  const [positive, setPositive] = useState(props.positive);
  const [margin, setMargin] = useState(props.margin);
  const [leverage, setLeverage] = useState(props.leverage);
  const [price, setPrice] = useState(props.price);
  const [quantity, setQuantity] = useState(props.quantity);
  const [balance, setBalance] = useState(props.balance);
  const valid = validAmount(price, market.precision) && validAmount(quantity);
  const cross = margin === "cross";
  const calc = estimate({
    market: { ...market, bid: valid ? price : "0", ask: valid ? price : "0" }, product: "futures",
    positive, rules, leverage, duration: 300, offset: 0,
  }, quantity);
  const tier = riskTier(rules, calc.notional);
  const error = !valid ? t("请填写有效的开仓价和数量。", "Enter a valid entry price and quantity.")
    : !tier ? t("超出该品种的风险限额。", "Market risk limit exceeded.")
    : leverage > tier.max_leverage ? t("该档最高杠杆为 ", "Max leverage for this tier ") + tier.max_leverage + "×"
    : cross && (!/^\d{1,18}(?:\.\d{1,8})?$/.test(balance) || calc.cash.gt(balance))
      ? t("余额需覆盖初始保证金和开仓手续费。", "Balance must cover margin and the opening fee.") : "";
  const level = !error && tier ? liquidationLevel(calc.price, positive, leverage, tier.maintenance_rate, cross
    ? { balance: new Decimal(balance).minus(calc.fee), quantity: new Decimal(quantity), fx: market.quote_per_usdt } : undefined) : null;
  return <div className="risk-calculator">
    <p>{market.symbol} · {t("假设只有本次仓位，忽略滑点及后续资金费。试算不会提交订单。",
      "One position, excluding slippage and future funding. This calculator places no orders.")}</p>
    <div className="direction">
      <button type="button" aria-pressed={positive} onClick={() => setPositive(true)}>{t("多", "Long")}</button>
      <button type="button" aria-pressed={!positive} onClick={() => setPositive(false)}>{t("空", "Short")}</button>
    </div>
    <Modes margin={margin} leverage={leverage} rules={rules} onMargin={setMargin} onLeverage={setLeverage} />
    <label className="input-row">{t("开仓价", "Entry")}<input inputMode="decimal" maxLength={16}
      value={price} onChange={e => setPrice(e.target.value.trim())} />{market.quote}</label>
    <label className="input-row">{t("数量", "Quantity")}<input inputMode="decimal" maxLength={16}
      value={quantity} onChange={e => setQuantity(e.target.value.trim())} />{market.base}</label>
    {cross && <label className="input-row">{t("开仓前可用余额", "Starting balance")}<input inputMode="decimal" maxLength={27}
      value={balance} onChange={e => setBalance(e.target.value.trim())} />USDT</label>}
    {valid && <dl className="estimate">
      <div><dt>{t("名义价值", "Notional")}</dt><dd>{amount(calc.notional.toFixed())} USDT</dd></div>
      <div><dt>{t("初始保证金", "Initial margin")}</dt><dd>{amount(calc.margin.toFixed())} USDT</dd></div>
      <div><dt>{t("开仓手续费", "Opening fee")}</dt><dd>{amount(calc.fee.toFixed())} USDT</dd></div>
      {tier && <div><dt>{t("维持保证金率", "Maintenance rate")}</dt><dd>{percent(tier.maintenance_rate)}</dd></div>}
    </dl>}
    {error ? <small className="down" role="alert">{error}</small> :
      <div className="risk-result"><b>{t("预计强平价", "Est. liquidation")}</b>
        <output>{level ? amount(level) + " " + market.quote : t("无正强平价", "No positive threshold")}</output>
      </div>}
  </div>;
}

export function ContractControls(props: Scenario & ModeProps & { time: number; exposure: string; projected: Decimal; simple?: boolean }) {
  const { rules, time, margin, position, market, exposure, projected, locked } = props;
  const t = useT();
  const [panel, setPanel] = useState<"limits" | "calculate">();
  const limits = t("风险限额", "Risk tiers");
  const calculate = t("强平计算器", "Liquidation calculator");
  const interval = rules.funding_interval;
  const rate = rules.funding_rate;
  return <div className="contract-controls">
    <Modes {...props} />
    {locked && <small><IconLock size={13}/>{t("本品种平仓并撤单后可切换模式。", "Clear positions and orders to switch modes.")}</small>}
    {margin === "cross" && <small>{t("全仓共用交易可用余额，亏损可能波及其他全仓仓位。",
      "Cross positions share trading cash. Losses can affect other cross positions.")}</small>}
    {position === "one_way" && <small>{t("单向开仓前请先平掉反向仓位并撤销反向委托。", "Close opposite positions and cancel opposite orders before switching sides.")}</small>}
    {!props.simple && rules.risk_tiers?.length ? <div className="contract-tools">
      <button type="button" onClick={() => setPanel("limits")}><IconShieldCheck size={15}/>{limits}</button>
      <button type="button" onClick={() => setPanel("calculate")}><IconCalculator size={15}/>{calculate}</button>
    </div> : null}
    {!props.simple && rate !== undefined && interval && <div className="contract-funding">
      <span>{t("练习资金费率", "Sim. funding")} · {interval / 3600}h</span>
      <b>{percent(rate)}</b>
      <span>{t("下次结算", "Next funding")}</span>
      <b>{utc(time - time % interval + interval).slice(0, 5)} UTC</b>
    </div>}
    {panel && createPortal(<Dialog title={panel === "limits" ? limits : calculate} close={() => setPanel(undefined)}>
      {panel === "limits" ? <Limits market={market} tiers={rules.risk_tiers ?? []} exposure={exposure} projected={projected} />
        : <Calculator {...props} />}
    </Dialog>, document.body)}
  </div>;
}

export function RiskMonitor({ risk, stale }: { risk: AccountRisk; stale: boolean }) {
  const t = useT();
  const delayed = stale || risk.stale;
  const ratio = risk.cross_ratio;
  const deficit = Number(risk.stress_deficit) > 0;
  const status = delayed ? t("估值待更新", "Awaiting fresh prices") : risk.warning ?
    t("强平风险预警", "Liquidation warning") : deficit ? t("组合保证金不足", "Portfolio margin shortfall") : t("正常", "Normal");
  return <section className="risk-monitor" aria-label={t("合约风险", "Contract risk")}>
    <div className="risk-title"><IconShieldCheck size={17}/>{t("合约风险", "Contract risk")}
      <span className={delayed ? "gold" : risk.warning ? "down" : deficit ? "gold" : "up"}>{status}</span>
    </div>
    <dl>
      <div><dt>{t("全仓风险率", "Cross risk ratio")}</dt><dd>{ratio === null ? "—" : fmt(ratio, 6, true) + "%"}</dd>
        {ratio !== null && <meter min={0} max={100} low={60} high={80} optimum={0}
          value={Number(ratio)} aria-label={t("全仓风险率", "Cross risk ratio")} />}</div>
      <div><dt>{t("全仓权益", "Cross equity")}</dt><dd>{amount(risk.cross_equity)}</dd></div>
      <div><dt>{t("全仓维持保证金", "Cross maintenance")}</dt><dd>{amount(risk.cross_maintenance)}</dd></div>
      {ratio !== null && risk.portfolio_margin && <>
        <div><dt>{t("组合保证金", "Portfolio margin")}</dt><dd>{amount(risk.portfolio_margin)}</dd></div>
        <div><dt>{t("全仓压力缓冲", "Cross stress buffer")} · ±{amount(risk.stress_pct)}%</dt>
          <dd>{amount(risk.stress_reserve)}</dd></div>
      </>}
      <div><dt>{t("逐仓保证金", "Isolated margin")}</dt><dd>{amount(risk.isolated_margin)}</dd></div>
      {Number(risk.cross_offset) > 0 && <div><dt>{t("全仓待抵扣", "Cross offset")}</dt><dd>{amount(risk.cross_offset)}</dd></div>}
      <div><dt>{t("合约名义价值", "Contract notional")}</dt><dd>{amount(risk.notional)}</dd></div>
      <div><dt>{t("可动用资金", "Spendable")}</dt><dd>{amount(risk.spendable)}</dd></div>
    </dl>
    <small>USDT · {t("全仓风险率为全仓维持保证金除以全仓权益，达到 100% 触发强平。",
      "Cross risk is maintenance divided by cross equity. Liquidation starts at 100%.")}</small>
    {ratio !== null && <small>{t("全仓强平价假设其他品种标记价不变。", "Cross thresholds assume unchanged marks for other markets.")}</small>}
  </section>;
}
