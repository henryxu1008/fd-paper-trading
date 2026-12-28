import type { Market, Product } from "./types";
import { products } from "./routes";
import { translate } from "./language";

export const pairName = (m: Pick<Market, "base" | "quote">) => m.base + "/" + m.quote;
export const routeFor = (p: Product, symbol: string) => products[p] + "/" + symbol;

const formatters = new Map<string, Intl.NumberFormat>();
export function fmt(value: number | string | null | undefined, digits = 2, trim = false): string {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "—";
  const key = digits + "-" + trim;
  let formatter = formatters.get(key);
  if (!formatter) {
    formatter = new Intl.NumberFormat("en-US", {
      minimumFractionDigits: trim ? 0 : digits, maximumFractionDigits: digits,
    });
    formatters.set(key, formatter);
  }
  return formatter.format(Number(value));
}

export const signed = (value: string | number, digits = 2) => (Number(value) > 0 ? "+" : "") + fmt(value, digits);
export const slippage = (bps: string | null) => bps == null ? "—" : signed(bps, 4) + " bp";
export const seconds = (value: string | number | null) => value == null ? "—" : fmt(value, 4, true) + " s";
export const tone = (value: string | number) => Number(value) > 0 ? "up" : Number(value) < 0 ? "down" : "neutral";
export const amount = (value: number | string | null | undefined) => fmt(value, 8, true);
export const utc = (time: number, full = false) => new Date(time * 1000).toISOString().slice(full ? 0 : 11, 19).replace("T", " ");
export const period = (seconds: number) => seconds >= 3600 ? seconds / 3600 + "h" : seconds / 60 + "m";

const searchKey = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\s\/-]/g, "");

export function findMarkets<T extends Pick<Market, "symbol" | "name_zh" | "name">>(markets: T[], term: string) {
  const q = searchKey(term);
  if (!q) return markets;
  return markets.filter(m => searchKey(m.symbol).includes(q) ||
    Object.values(translate).some(t => searchKey(t(m.name_zh, m.name)).includes(q)));
}
