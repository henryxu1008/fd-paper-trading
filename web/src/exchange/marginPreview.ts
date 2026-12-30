import Decimal from "decimal.js";
import { estimate, riskTier, validAmount, type Ticket } from "./estimate";
import type { AccountRisk, RiskTier } from "./types";

export const highLeverage = 20;

// Assumes execution of the submitted size, including the remainder of
// limits at their stated price. Never free collateral on an existing lot.
export function projectedCross(risk: AccountRisk, order: Ticket, fill: ReturnType<typeof estimate>,
                               qty: string, tier: RiskTier) {
  if (risk.stale || !validAmount(qty)) return;
  const size = fill.pending ? new Decimal(qty) : fill.filled;
  if (!size.gt(0)) return;
  const mark = new Decimal(order.market.mark_price ?? order.market.price);
  const value = mark.times(size).div(order.market.quote_per_usdt);
  const movement = value.minus(fill.notional).times(order.positive ? 1 : -1);
  const equity = movement.plus(risk.cross_equity).minus(fill.fee);
  const required = value.times(tier.maintenance_rate).plus(risk.cross_maintenance);
  return equity.gt(0) ? required.times(100).div(equity) : new Decimal(100);
}

// The cap depends on the larger of admission notional and execution value.
// Instead of dividing by the last price, search the existing depth estimate
// over integer lot counts. Never increase a proposed quantity.
export function fitTier(order: Ticket, qty: string, exposure: string, leverage: number, available: string) {
  if (!validAmount(qty) || !order.rules.risk_tiers?.length || order.product !== "futures") return "";
  const step = new Decimal(order.rules.quantity_step);
  let lo = new Decimal(0), hi = new Decimal(qty).div(step).floor();
  while (lo.lt(hi)) {
    const n = lo.plus(hi).div(2).ceil();
    const fill = estimate(order, n.times(step).toFixed());
    const tier = riskTier(order.rules, fill.riskNotional.plus(exposure));
    if (tier && tier.max_leverage >= leverage && fill.cash.lte(available) &&
      (fill.pending || fill.left.isZero())) lo = n;
    else hi = n.minus(1);
  }
  const fitted = lo.times(step).toFixed();
  return lo.gt(0) && estimate(order, fitted).notional.gte(1) ? fitted : "";
}
