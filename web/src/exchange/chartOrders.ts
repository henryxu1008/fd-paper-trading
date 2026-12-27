import { LineStyle, type ISeriesApi } from "lightweight-charts";
import { sideLabel, type Translate } from "./language";
import type { Market, Portfolio, Product } from "./types";

export interface OrderLine {
  price: number;
  title: string;
  color: string;
  pending: boolean;
}

// Bound the number of price-axis badges. Aggregate coincident levels, but keep
// open orders distinct from holdings (an order can fill at the average cost).
export function orderLines(wallet: Portfolio | undefined, product: Product, market: Market, t: Translate): OrderLine[] {
  if (!wallet) return [];
  const groups = new Map<string, OrderLine & { count: number }>();
  function add(value: string | null, title: string, color: string, pending = false) {
    const price = Number(value);
    if (!Number.isFinite(price) || price <= 0) return;
    const key = [title, price, pending].join("/");
    const same = groups.get(key);
    if (same) same.count++;
    else groups.set(key, { price, title, color, pending, count: 1 });
  }

  if (product === "spot") {
    const h = wallet.holdings.find(item => item.symbol === market.symbol);
    if (h && Number(h.quantity) > 0) add(h.avg_price, t("持仓均价", "Avg. cost"), "#e7b84c");
  }
  for (const row of wallet.active) {
    if (row.symbol !== market.symbol || row.product !== product) continue;
    const title = t(...sideLabel[row.side]);
    const color = ["BUY", "LONG", "CALL"].includes(row.side) ? "#0ecb81" : "#f6465d";
    if (row.status === "PENDING") {
      add(row.limit_price, title + " · " + t("限价", "Limit"), color, true);
      if (row.plan?.stop_price && !row.plan.triggered_at && row.plan.oco_leg !== "limit") {
        add(row.plan.stop_price, title + " · " + t("触发价", "Stop"), color, true);
      }
    } else if (row.status === "ACTIVE") {
      add(product === "options" ? row.strike : row.entry_price, title +
        " · " + (product === "options" ? t("行权价", "Strike") : t("开仓价", "Entry")), color);
    }
  }
  const distance = (line: OrderLine) => Math.abs(line.price - Number(market.price));
  return [...groups.values()].sort((a, b) => Number(a.pending) - Number(b.pending) || distance(a) - distance(b))
    .slice(0, 6).map(({ count, ...line }) => count > 1 ? { ...line, title: line.title + " ×" + count } : line);
}

export function renderOrderLines(series: ISeriesApi<"Candlestick"> | ISeriesApi<"Area">, annotations: OrderLine[]) {
  const lines = annotations.map(({ price, title, color, pending }) => series.createPriceLine({
    price, color, title, axisLabelVisible: true, lineWidth: 1,
    lineStyle: pending ? LineStyle.Dashed : LineStyle.Solid,
  }));
  return () => lines.forEach(line => series.removePriceLine(line));
}
