import Decimal from "decimal.js";
import { currentQuote } from "./marketSnapshot";
import type { Level, Market, OpenTrade, Product, Rules, SpotExecution } from "./types";

const Money = Decimal.clone({ precision: 40 });
const debit = (n: Decimal) => n.toDecimalPlaces(8, Decimal.ROUND_CEIL);
const credit = (n: Decimal) => n.toDecimalPlaces(8, Decimal.ROUND_FLOOR);
const decimal = /^(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?$/;
const maxQuantity = new Money("999999999.999999");

export function validAmount(input: string, digits = 6) {
  if (!decimal.test(input)) return false;
  const number = new Money(input);
  return number.gt(0) && number.decimalPlaces() <= digits;
}

// A synthetic market keeps its closing frame tradable for inventory sales.
// A closed public feed has no executable depth, including for sales.
export function marketAllows(market: Market, selling: boolean) {
  return currentQuote(market) || (selling && !market.source && !market.open &&
    !!market.observed_at && (!market.quality || market.quality === "closed"));
}

// Use the existing executable ladder when present. The wallet can only
// estimate at the best quote. Allocate fees like rules.close_amounts.
export function closePreview(row: OpenTrade, market: Market, rules: Rules, text: string, levels?: Level[]) {
  if (!validAmount(text) || row.product !== "futures" || !row.entry_price || row.symbol !== market.symbol ||
      row.fresh === false || new Money(text).gt(row.quantity)) return;
  const long = row.side === "LONG";
  const quote = long ? market.bid : market.ask;
  if (new Money(quote).lte(0)) return;
  const fill = estimate({ product: "futures", positive: !long, market, rules, leverage: row.leverage ?? 1,
    duration: 300, offset: 0, levels }, text);
  const size = fill.filled;
  const portion = (n: string) => size.eq(row.quantity) ? new Money(n) :
    credit(new Money(n).times(size).div(row.quantity));
  const margin = portion(row.collateral);
  const movement = fill.price.minus(row.entry_price).times(long ? 1 : -1).times(size).div(market.quote_per_usdt);
  const gross = credit(margin.plus(movement));
  const available = row.margin_mode === "cross" ? gross : Money.max(0, gross);
  const fee = row.margin_mode === "cross" ? fill.fee : Money.min(available, fill.fee);
  const net = available.minus(fee).minus(margin).minus(portion(row.fee)).plus(portion(row.plan?.funding ?? "0"));
  return { filled: size, fee, net, left: new Money(row.quantity).minus(size), depth: !!levels };
}

// Entry size is tested at the best eligible quote. A crossing limit is
// still reserved at the user's limit for any remainder that rests.
export function limitQuote(positive: boolean, requested: Decimal, quote: Decimal) {
  const crossing = positive ? requested.gte(quote) : requested.lte(quote);
  return { crossing, basis: crossing ? quote : requested };
}

export function riskTier(rules: Rules, exposure: Decimal) {
  return rules.risk_tiers?.find(tier => exposure.lte(tier.limit));
}

// The sandbox uses each fill's locked maintenance rate. For cross margin, an
// independent scenario uses the USDT balance after the opening fee. Live
// multi-position thresholds are calculated by the server from all open lots.
export function liquidationLevel(price: Decimal, positive: boolean, leverage: number,
  maintenance: string, cross?: { balance: Decimal; quantity: Decimal; fx: string }) {
  if (cross && (cross.quantity.lte(0) || cross.balance.lte(0))) return null;
  const cushion = cross ? cross.balance.times(cross.fx).div(cross.quantity) : price.div(leverage);
  const rate = new Money(maintenance);
  const threshold = positive ? price.minus(cushion).div(new Money(1).minus(rate))
    : price.plus(cushion).div(rate.plus(1));
  return threshold.gt(0) ? threshold.toFixed(8) : null;
}

export interface Ticket {
  product: Product;
  positive: boolean;
  market: Market;
  rules: Rules;
  limit?: string;
  stop?: string;
  levels?: Level[];
  execution?: SpotExecution;
  protectiveSell?: boolean;
  leverage: number;
  duration: number;
  offset: number;
}

/** Preview only. Settlement uses the execution quote and database balance on the server. */
export function estimate(ticket: Ticket, quantity: string) {
  const { product, positive, market, rules, limit, leverage, duration, offset } = ticket;
  const zero = new Money(0);
  const qty = validAmount(quantity) ? new Money(quantity) : zero;
  const fx = new Money(market.quote_per_usdt);
  const tick = new Money(10).pow(-market.precision);
  const mark = new Money(market.price);
  const quote = product === "options" ? mark : new Money(positive ? market.ask : market.bid);
  const requested = limit !== undefined && validAmount(limit, market.precision) ? new Money(limit) : undefined;
  const stop = ticket.stop && validAmount(ticket.stop, market.precision) ? new Money(ticket.stop) : undefined;
  const eligibleLimit = !stop && requested ? limitQuote(positive, requested, quote) : undefined;
  const crossing = eligibleLimit?.crossing ?? false;
  const basis = requested ?? stop ?? quote;
  const strike = mark.plus(tick.times(positive ? offset : -offset));
  const rate = product === "options" ? zero : new Money(product === "spot" ? rules.spot_fee : rules.futures_fee);
  const premiumPerUnit = Money.max(tick, mark.times(rules.premiums[duration]));
  const selling = product === "spot" && !positive;
  const waiting = selling && ticket.protectiveSell;
  const policy = ticket.execution;
  const immediate = policy?.time_in_force === "IOC" || policy?.time_in_force === "FOK";
  const eligible = !stop && !selling && (limit === undefined || immediate)
    ? ticket.levels?.filter(level => !requested || requested.gte(level.price)) : undefined;
  const depthLimit = eligible?.length ? eligible[eligible.length - 1].total : undefined;
  const step = new Money(rules.quantity_step);
  const clip = policy?.display_quantity && validAmount(policy.display_quantity) ? new Money(policy.display_quantity) : undefined;

  // Only the first released slice can cross the current book. Remaining
  // inventory stays reserved at the limit, including unreleased slices.
  function released(size: Decimal) {
    if (clip) return Money.min(size, clip);
    if (policy?.twap_slices) return size.div(step).div(policy.twap_slices).floor().times(step);
    return size;
  }

  function amounts(size: Decimal) {
    const depth = ticket.levels;
    const executable = !waiting && !stop && (limit === undefined || crossing);
    const visible = released(size);
    let left = visible, value = zero;
    if (executable && depth && product !== "options") {
      for (const level of depth) {
        const px = new Money(level.price);
        if (left.eq(0) || (requested && (positive ? px.gt(requested) : px.lt(requested)))) break;
        const fill = Money.min(left, level.quantity);
        value = value.plus(fill.times(px));
        left = left.minus(fill);
      }
    } else if (executable) {
      value = quote.times(visible);
      left = zero;
    }
    let filled = visible.minus(left);
    const rejected = (policy?.post_only === true && crossing) ||
      (policy?.time_in_force === "FOK" && filled.lt(size));
    if (rejected) {
      value = zero;
      filled = zero;
    }
    left = size.minus(filled);
    const price = filled.gt(0) ? value.div(filled) : crossing ? quote : basis;
    const pending = !immediate && !rejected && left.gt(0) && (!!requested || !!stop);
    const residual = pending ? basis.times(left).div(fx) : zero;
    const fillValue = value.div(fx);
    const notional = fillValue.plus(residual);
    const fee = debit(fillValue.times(rate)).plus(debit(residual.times(rate)));
    const margin = product === "futures" ? debit(fillValue.div(leverage)).plus(debit(residual.div(leverage))) : zero;
    const premium = debit(premiumPerUnit.times(size).div(fx));
    const cash = selling ? credit(notional.minus(fee)) :
      product === "options" ? premium : product === "futures" ? margin.plus(fee) : debit(fillValue).plus(debit(residual)).plus(fee);
    return { price, notional, fee, margin, premium, cash, filled, left, pending, visible, rejected };
  }

  function sizeFor(available: string, percentage: number, excludeFee = false) {
    if ((limit !== undefined && !requested) || (ticket.stop !== undefined && !stop)) return "";
    const budget = new Money(available).times(percentage).div(100);
    let price = crossing || (!stop && !requested) ? quote : basis;
    // A short can sweep cheaper bids. Use the lowest eligible price as the
    // upper bound for sizing and then search against the actual depth.
    if (!positive && product === "futures" && !stop && (crossing || !requested)) {
      price = requested ?? new Money(ticket.levels?.[ticket.levels.length - 1]?.price ?? quote);
    }
    const unit = product === "options" ? premiumPerUnit :
      price.times((excludeFee ? zero : rate).plus(new Money(1).div(product === "futures" ? leverage : 1)));
    if (unit.lte(0)) return "";
    const raw = selling ? budget : budget.times(fx).div(unit);
    // When no levels qualify, keep the entered size so validation can
    // explain the price problem without reporting an empty size.
    const bound = Money.min(maxQuantity, depthLimit ?? maxQuantity);
    let units = Money.min(raw, bound).div(step).floor();
    // Fees and margin round up separately. Find the last affordable lot even when one
    // currency step covers several lots, e.g. a 100x position on a low-priced instrument.
    const required = (lots: Decimal) => {
      const a = amounts(lots.times(step));
      return excludeFee ? product === "futures" ? a.margin : a.notional : a.cash;
    };
    if (!selling && required(units).gt(budget)) {
      let low = zero;
      while (units.minus(low).gt(1)) {
        const mid = low.plus(units).div(2).floor();
        if (required(mid).lte(budget)) low = mid;
        else units = mid;
      }
      units = low;
    }
    return units.gt(0) ? units.times(step).toFixed() : "";
  }
  // Spot minimums use the requested size and the best eligible quote,
  // even when an IOC can only fill part of it on this tick.
  const orderValue = (eligibleLimit?.basis ?? basis).times(qty).div(fx);
  const estimate = amounts(qty);
  // Mirror risk.admit at entry and fill. Market orders are admitted at the
  // best quote for the full size, limits at the requested price. A short
  // can execute at a higher price, and a GTC remainder stays reserved.
  const admission = basis.times(qty).div(fx);
  const riskNotional = product === "futures" ? Money.max(admission, estimate.notional) : zero;
  return { crossing, ...estimate, strike, selling, sizeFor, depthLimit, orderValue, riskNotional };
}
