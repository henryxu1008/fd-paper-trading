import { amount, fmt, tone } from "./format";
import { useT } from "./language";

interface Margin {
  equity: string; maintenance: string; ratio: string; breach: boolean; warning: boolean; exiting: boolean;
  stale: boolean; spendable: string; cross_collateral: string; portfolio_margin: string;
  stress_reserve: string; stress_pct: string; stress_deficit: string; cross_offset: string;
}

interface Position {
  id: string; symbol: string; side: "LONG" | "SHORT"; quantity: string; leverage: number; entry: string;
  margin_mode: "isolated" | "cross"; collateral: string; rate: string; offset: string;
  maintenance: string; projected_maintenance: string; value: string; change: string;
  liquidation_price: string | null; projected_liquidation_price: string | null;
  direction: "below" | "above" | null; breach: boolean; warning: boolean; exiting: boolean; fresh: boolean;
}

export interface RiskSnapshot {
  cross: Margin | null; projected_cross: Margin | null;
  assets?: Record<"available" | "funding_account" | "converted" | "reserved" |
    "spot" | "futures" | "options" | "copy_value", string>;
  gross?: string; linear_net?: string; positions?: Position[];
}

function Lot({ lot }: { lot: Position }) {
  const t = useT();
  const edge = (price: string | null) => price === null ? t("无正强平价", "No positive threshold")
    : (lot.direction === "below" ? "≤ " : "≥ ") + fmt(price, 12, true);
  return <details className="margin-lot">
    <summary>
      <b>{lot.symbol}</b> · {lot.side === "LONG" ? t("永续多仓", "Perp long") : t("永续空仓", "Perp short")}
      {" · "}{lot.margin_mode === "cross" ? t("全仓", "Cross") : t("逐仓", "Isolated")} {lot.leverage}×
      <small> #{lot.id.slice(0, 8)}</small>
      <span className={tone(lot.change)}>{Number(lot.change) > 0 && "+"}{amount(lot.change)} USDT</span>
      {!lot.fresh && <strong className="gold">{t("估值待更新", "Awaiting fresh prices")}</strong>}
      {lot.exiting || lot.breach ? <strong className="down">{t("情景触线或强平中", "Scenario breach or liquidation in progress")}</strong>
        : lot.warning && <strong className="gold">{t("强平风险预警", "Liquidation warning")}</strong>}
    </summary>
    <dl>
      <div><dt>{t("数量", "Quantity")} × {t("开仓价", "Entry price")}</dt>
        <dd>{amount(lot.quantity)} × {fmt(lot.entry, 12, true)}</dd></div>
      <div><dt>{t("持仓保证金", "Position margin")}</dt><dd>{amount(lot.collateral)}</dd></div>
      <div><dt>{t("仓位权益", "Position equity")}</dt><dd>{amount(lot.value)}</dd></div>
      {Number(lot.offset) > 0 && <div><dt>{t("全仓待抵扣", "Cross offset")}</dt><dd>{amount(lot.offset)}</dd></div>}
      <div><dt>{t("维持保证金率", "Maintenance rate")}</dt><dd>{amount(Number(lot.rate) * 100)}%</dd></div>
      <div><dt>{t("维持保证金", "Maintenance margin")}</dt>
        <dd>{amount(lot.maintenance)} → {amount(lot.projected_maintenance)}</dd></div>
      <div><dt>{t("强平价", "Liquidation price")}</dt>
        <dd>{edge(lot.liquidation_price)}{lot.liquidation_price !== lot.projected_liquidation_price &&
          <> → {edge(lot.projected_liquidation_price)}</>}</dd></div>
    </dl>
  </details>;
}

export function PortfolioMargin({ data }: { data: RiskSnapshot }) {
  const t = useT();
  const { assets, positions, cross, projected_cross: after } = data;
  if (!assets) return null;
  return <section className="panel portfolio-margin">
    <h2>{t("资产与敞口", "Assets and exposure")} · USDT</h2>
    <dl>
      <div><dt>{t("总敞口", "Gross exposure")}</dt><dd>{amount(data.gross)}</dd></div>
      <div><dt>{t("线性净敞口", "Linear net exposure")}</dt><dd>{amount(data.linear_net)}</dd></div>
      <div><dt>{t("交易可用", "Trading cash")}</dt><dd>{amount(assets.available)}</dd></div>
      <div><dt>{t("挂单冻结", "Order reserves")}</dt><dd>{amount(assets.reserved)}</dd></div>
    </dl>
    <p>{t("总敞口包含期权标的名义金额。线性净敞口按现货和计划持仓加永续多仓、减永续空仓计算。",
      "Gross includes option underlying notional. Linear net is spot and plan holdings plus long perps minus short perps.")}</p>
    <details>
      <summary>{t("查看权益构成", "View equity breakdown")}</summary>
      <dl>
        <div><dt>{t("交易可用", "Trading cash")}</dt><dd>{amount(assets.available)}</dd></div>
        <div><dt>{t("挂单冻结", "Order reserves")}</dt><dd>{amount(assets.reserved)}</dd></div>
        <div><dt>{t("资金账户", "Funding account")}</dt><dd>{amount(assets.funding_account)}</dd></div>
        <div><dt>{t("兑换币种估值", "Converted currencies")}</dt><dd>{amount(assets.converted)}</dd></div>
        <div><dt>{t("现货市值", "Spot value")}</dt><dd>{amount(assets.spot)}</dd></div>
        <div><dt>{t("永续合约", "Perpetuals")}</dt><dd>{amount(assets.futures)}</dd></div>
        <div><dt>{t("期权内在价值", "Option intrinsic value")}</dt><dd>{amount(assets.options)}</dd></div>
        <div><dt>{t("计划总权益", "Total plan equity")}</dt><dd>{amount(assets.copy_value)}</dd></div>
      </dl>
    </details>
    {cross && after && <>
      <h3>{t("组合保证金", "Portfolio margin")} · {t("当前 → 情景", "Current → scenario")}</h3>
      <dl>
        <div><dt>{t("全仓已缴保证金", "Posted cross margin")}</dt><dd>{amount(cross.cross_collateral)}</dd></div>
        <div><dt>{t("全仓压力缓冲", "Cross stress buffer")} · ±{amount(cross.stress_pct)}%</dt>
          <dd>{amount(cross.stress_reserve)} → {amount(after.stress_reserve)}</dd></div>
        <div><dt>{t("组合保证金", "Portfolio margin")}</dt>
          <dd>{amount(cross.portfolio_margin)} → {amount(after.portfolio_margin)}</dd></div>
        <div><dt>{t("可动用资金", "Spendable")}</dt><dd>{amount(cross.spendable)} → {amount(after.spendable)}</dd></div>
      </dl>
      <p>{t("测试账户按各品种独立逆向波动计算缓冲。全仓保留已缴保证金与维持保证金加缓冲两者中的较大值。仅限制动用交易现金，强平线不变。",
        "This calculation shocks each symbol independently. Cross margin protects the greater of posted margin and maintenance plus the buffer. It limits cash use without moving liquidation thresholds.")}</p>
      {cross.stale && <p role="status" className="gold">{t("全仓行情异常，暂停动用交易现金。", "Cross prices are unreliable. Trading cash is frozen.")}</p>}
      {(Number(cross.stress_deficit) > 0 || Number(after.stress_deficit) > 0) &&
        <p role="status" className="gold">{t("组合保证金缺口", "Portfolio margin deficit")} · {amount(cross.stress_deficit)} → {amount(after.stress_deficit)}</p>}
    </>}
    {!!positions?.length && <>
      <h3>{t("逐笔保证金与强平边界", "Margin and liquidation by position")} · {t("当前 → 情景", "Current → scenario")}</h3>
      <p>{t("全仓强平价假设其他品种标记价不变。", "Cross thresholds assume unchanged marks for other markets.")}</p>
      {positions.map(lot => <Lot key={lot.id} lot={lot} />)}
    </>}
  </section>;
}
