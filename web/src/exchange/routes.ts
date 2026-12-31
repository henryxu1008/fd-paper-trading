import { matchPath } from "react-router-dom";
import type { Product } from "./types";

export const pages = {
  markets: "/markets",
  data: "/data-center",
  research: "/research",
  leaders: "/copy-trading",
  wallet: "/wallet",
  funding: "/funding",
  accounting: "/accounting",
  social: "/social",
  account: "/account",
  messages: "/messages",
  orders: "/orders",
  orderCenter: "/order-center",
  review: "/review",
  journal: "/journal",
  discipline: "/discipline",
  security: "/security",
  admin: "/admin",
  adminIdentity: "/admin/identity-reviews",
  adminNile: "/admin/nile-funding",
  adminRealFunding: "/admin/real-funding",
  assistant: "/assistant",
  mobile: "/mobile",
  quick: "/quick",
  developer: "/developer",
  connections: "/connections",
  venues: "/venues",
  strategies: "/strategies",
  bots: "/bots",
  stress: "/stress",
  support: "/support",
  activities: "/activities",
  invites: "/invitations",
};
export const products: Record<Product, string> = { spot: "/trade", futures: "/futures", options: "/options" };

// The active pair belongs to the route even while the first snapshot is loading.
export function tradeSymbol(pathname: string) {
  return /^\/(?:trade|quick|futures|options)\/([a-z]{5,12})\/?$/i.exec(pathname)?.[1].toUpperCase();
}

// The compact ticket can only issue a local spot command. Pair, side, account
// and quote are still checked under the shared Web Lock in ExchangeProvider.
export function acceptsTicket(path: string, product: Product, symbol: string) {
  const root = path.toLowerCase().split("/")[1];
  return tradeSymbol(path) === symbol &&
    ("/" + root === products[product] || (product === "spot" && "/" + root === pages.quick));
}

export const directions = {
  spot: ["buy", "sell"], futures: ["long", "short"], options: ["call", "put"],
} as const;

export function ticketSide(product: Product, search: string) {
  const [up, down] = directions[product];
  return new URLSearchParams(search).get("side")?.toLowerCase() === down ? down : up;
}

// The login return allowlist comes from the same route map as the router. Never redirect
// to another origin or the sign-in form, even if the stored router state is malformed.
export function afterLogin(from: unknown, trial = false) {
  const home = trial ? "/" : products.spot + "/BTCUSDT";
  if (typeof from !== "string" || !from.startsWith("/") || from.startsWith("//") || from.includes("\\")) return home;
  const path = from.split(/[?#]/, 1)[0];
  if (Object.values(pages).some(page => matchPath(page, path))) return from;
  return [...Object.values(products), pages.quick].some(page => {
    const match = matchPath(page + "/:symbol", path);
    return match && /^[A-Za-z]{5,12}$/.test(match.params.symbol ?? "");
  }) ? from : home;
}
