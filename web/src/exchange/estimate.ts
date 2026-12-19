import Decimal from "decimal.js";
import type { Market, Product, Rules } from "./types";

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

export interface Ticket {
  product: Product;
  positive: boolean;
  market: Market;
  rules: Rules;
  limit?: string;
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
  const crossing = !!requested && (positive ? requested.gte(quote) : requested.lte(quote));
  const price = limit === undefined || crossing ? quote : requested ?? zero;
  const strike = mark.plus(tick.times(positive ? offset : -offset));
  const rate = product === "options" ? zero : new Money(product === "spot" ? rules.spot_fee : rules.futures_fee);
  const premiumPerUnit = Money.max(tick, mark.times(rules.premiums[duration]));
  const selling = product === "spot" && !positive;

  function amounts(size: Decimal) {
    const notional = price.times(size).div(fx);
    const fee = debit(notional.times(rate));
    const margin = product === "futures" ? debit(notional.div(leverage)) : zero;
    const premium = debit(premiumPerUnit.times(size).div(fx));
    const cash = selling ? credit(notional.minus(fee)) :
      product === "options" ? premium : product === "futures" ? margin.plus(fee) : debit(notional.plus(fee));
    return { notional, fee, margin, premium, cash };
  }

  function sizeFor(available: string, percentage: number) {
    const budget = new Money(available).times(percentage).div(100);
    const unit = product === "options" ? premiumPerUnit :
      price.times(rate.plus(new Money(1).div(product === "futures" ? leverage : 1)));
    if (unit.lte(0)) return "";
    const raw = selling ? budget : budget.times(fx).div(unit);
    const step = new Money(rules.quantity_step);
    let units = Money.min(raw, maxQuantity).div(step).floor();
    // Fees and margin round up separately. Find the last affordable lot even when one
    // currency step covers several lots, e.g. a 100x position on a low-priced instrument.
    if (!selling && amounts(units.times(step)).cash.gt(budget)) {
      let low = zero;
      while (units.minus(low).gt(1)) {
        const mid = low.plus(units).div(2).floor();
        if (amounts(mid.times(step)).cash.lte(budget)) low = mid;
        else units = mid;
      }
      units = low;
    }
    return units.gt(0) ? units.times(step).toFixed() : "";
  }
  return { price, crossing, ...amounts(qty), strike, selling, sizeFor };
}
