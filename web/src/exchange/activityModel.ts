import type { Portfolio, Product, Result } from "./types";

export const activityTabs = ["holdings", "orders", "futures", "options", "history"] as const;
export type ActivityTab = typeof activityTabs[number];
export type ActivityRequest = { tab: ActivityTab; focusOrders?: boolean };

// The same activity list serves the wallet, the desktop terminal, and a
// product-specific mobile panel. Never count pending orders as open lots.
const panels: Record<Product, readonly ActivityTab[]> = {
  spot: ["orders", "holdings"], futures: ["futures", "orders"], options: ["options"],
};

export function manualFilters(product: Product, symbol?: string) {
  const filters = new URLSearchParams();
  if (symbol) filters.set("symbol", symbol);
  filters.set("product", product);
  filters.set("source", "manual");
  return filters;
}

export function panelTabs(product?: Product) {
  return product ? panels[product] : activityTabs;
}

export function panelCount(wallet: Portfolio, product: Product, symbol: string) {
  const status = product === "spot" ? "PENDING" : "ACTIVE";
  return wallet.active.filter(row => row.symbol === symbol && row.product === product && row.status === status).length;
}

export function activityScope(wallet: Portfolio, symbol?: string, product?: Product): Portfolio {
  if (!symbol && !product) return wallet;
  return { ...wallet,
    active: wallet.active.filter(row => (!symbol || row.symbol === symbol) && (!product || row.product === product)),
    holdings: symbol ? wallet.holdings.filter(row => row.symbol === symbol) : wallet.holdings,
  };
}

export function receiptTab(placed: Result, product: Product, symbol?: string): ActivityTab | undefined {
  const fill = placed.execution;
  if ((fill?.symbol && fill.symbol !== symbol) || (fill?.product && fill.product !== product)) return;
  if (placed.event === "HOLD" || fill?.resting) return "orders";
  return product === "spot" ? "holdings" : product;
}
