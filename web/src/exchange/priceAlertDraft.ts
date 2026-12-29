import Decimal from "decimal.js";
import { validAmount } from "./estimate";
import type { Market } from "./types";

export type Direction = "above" | "below";
export interface AlertInput { symbol: string; direction: Direction; target: string }
export interface PriceAlert extends AlertInput { id: string; created_at: number }
export const emptyDraft = { above: "", below: "", percent: "", base: "" };

// Capture both targets on edit. A later quote can invalidate the selected
// price, but must never silently move either side of a confirmed preview.
function preview(market: Market, distance: Decimal, percent: string) {
  const price = new Decimal(market.price);
  const above = price.plus(distance).toFixed(market.precision, Decimal.ROUND_UP);
  const below = price.minus(distance).toFixed(market.precision, Decimal.ROUND_DOWN);
  return {
    above: validAmount(above, market.precision) ? above : "",
    below: validAmount(below, market.precision) ? below : "",
    base: market.price,
    percent,
  };
}

export function fromPercentage(market: Market, percent: string) {
  if (!validAmount(percent) || !validAmount(market.price)) return { ...emptyDraft, percent };
  return preview(market, new Decimal(market.price).mul(percent).div(100), percent);
}

export function fromTarget(market: Market, direction: Direction, target: string) {
  const input = { ...emptyDraft, [direction]: target };
  if (!validAmount(target, market.precision) || !validAmount(market.price)) return input;
  const distance = new Decimal(target).minus(market.price).mul(direction === "above" ? 1 : -1);
  if (distance.lte(0)) return input;
  const percent = distance.mul(100).div(market.price).toDecimalPlaces(6).toFixed();
  return { ...preview(market, distance, percent), [direction]: target };
}

export function matchesAlert(existing: PriceAlert, request: AlertInput) {
  return existing.symbol === request.symbol && existing.direction === request.direction &&
    new Decimal(existing.target).eq(request.target);
}
