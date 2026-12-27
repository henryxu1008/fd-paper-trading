import type { Translate } from "./language";
import { automationEvent } from "./strategyLabels";
import type { EventKind, Origin, Product, Side, Template } from "./types";

export interface Message {
  id: number;
  time: number;
  read: boolean;
  category: "trade" | "price" | "risk" | "option";
  kind: EventKind | "PRICE_ABOVE" | "PRICE_BELOW" | "LIQUIDATION_RISK" | "OPTION_DUE"
    | "LIQUIDATION_WAITING" | "LIQUIDATION_PARTIAL";
  symbol: string;
  product: Product;
  side?: Side;
  leader?: string;
  origin?: Origin;
  template?: Template;
  alias?: string;
  price?: string;
  quantity?: string;
  remaining?: string;
  target?: string;
  liquidation_price?: string;
  expires_at?: number;
  sequence?: number;
  trade_id?: string;
}

export function showPriceAlerts(params: URLSearchParams) {
  return !!params.get("symbol") && params.get("tab") !== "inbox";
}

export function messageTitle(kind: Message["kind"], t: Translate, origin?: Origin) {
  switch (kind) {
    case "PRICE_ABOVE": return t("价格已涨至目标", "Upper target reached");
    case "PRICE_BELOW": return t("价格已跌至目标", "Lower target reached");
    case "LIQUIDATION_RISK": return t("接近强平价", "Near liquidation");
    case "LIQUIDATION_WAITING": return t("已触发强平，等待成交", "Liquidation triggered, awaiting liquidity");
    case "LIQUIDATION_PARTIAL": return t("强平部分成交", "Partial liquidation fill");
    case "OPTION_DUE": return t("期权即将到期", "Option expiring soon");
    default: return automationEvent(kind, origin, t);
  }
}
