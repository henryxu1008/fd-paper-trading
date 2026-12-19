import { eventLabel, type Translate } from "./language";
import type { EventKind, Product, Side } from "./types";

export interface Message {
  id: number;
  time: number;
  read: boolean;
  category: "trade" | "price" | "risk" | "option";
  kind: EventKind | "PRICE_ABOVE" | "PRICE_BELOW" | "LIQUIDATION_RISK" | "OPTION_DUE";
  symbol: string;
  product: Product;
  side?: Side;
  leader?: string;
  price?: string;
  quantity?: string;
  target?: string;
  liquidation_price?: string;
  expires_at?: number;
  sequence?: number;
  trade_id?: string;
}

export function messageTitle(kind: Message["kind"], t: Translate) {
  switch (kind) {
    case "PRICE_ABOVE": return t("价格已涨至目标", "Upper target reached");
    case "PRICE_BELOW": return t("价格已跌至目标", "Lower target reached");
    case "LIQUIDATION_RISK": return t("接近强平价", "Near liquidation");
    case "OPTION_DUE": return t("期权即将到期", "Option expiring soon");
    default: return t(...eventLabel[kind]);
  }
}
