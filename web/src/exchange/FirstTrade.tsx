import { useState } from "react";
import { Link } from "react-router-dom";
import { IconCircleCheck, IconClock, IconRoute, IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { utc } from "./format";
import { useT } from "./language";
import { pages } from "./routes";
import { firstTradePrefix } from "./ownerStorage";
import type { Market, Portfolio } from "./types";
import "./first-trade.css";

type Step =
  | { kind: "ready" }
  | { kind: "pending"; symbol: string; id: string }
  | { kind: "filled"; symbol: string; id: string; time: number };

function progress(wallet: Portfolio): Step | undefined {
  // The latest ledger page must include the start of this practice balance.
  // Absence of a fill on a truncated page is not evidence of a new account.
  const { entries } = wallet.history;
  const start = entries.findIndex(e => e.kind === "GRANT" || e.kind === "RESET");
  if (start < 0 || entries[0].sequence !== wallet.sequence ||
      entries[start].sequence + start !== wallet.sequence) return;
  const current = entries.slice(0, start);
  const fills = current.filter(e => ["BUY", "SELL", "OPEN", "PREMIUM", "COPY_BUY", "COPY_SELL", "COPY_OPEN", "COPY_CLOSE"].includes(e.kind));
  if (fills.length) {
    const [fill] = fills;
    // Several partial executions can belong to one manual order.
    const id = fill.parent_id ?? fill.id;
    if (!id || !fill.symbol || fills.some(e => e.product !== "spot" || (e.parent_id ?? e.id) !== id ||
        (e.kind !== "BUY" && e.kind !== "SELL"))) return;
    return { kind: "filled", symbol: fill.symbol, id, time: fill.time };
  }
  const resting = wallet.active.find(o => o.status === "PENDING");
  if (!resting) return { kind: "ready" };
  if (resting.product === "spot") return { kind: "pending", symbol: resting.symbol, id: resting.id };
}

function ReceiptLinks({ step }: { step: Exclude<Step, { kind: "ready" }> }) {
  const t = useT();
  const search = new URLSearchParams({ symbol: step.symbol, product: "spot", source: "manual" });
  const order = pages.orders + "?" + search + "&order_id=" + encodeURIComponent(step.id);
  // An order may have been placed on an earlier day than its first fill.
  if (step.kind === "filled") {
    const day = utc(step.time, true).slice(0, 10);
    search.set("start", day);
    search.set("end", day);
  }
  return <div className="first-trade-links">
    <Link to={order}>
      {step.kind === "pending" ? t("核对这笔委托", "Check pending order") : t("查看成交单", "View order details")}
    </Link>
    {step.kind === "filled" && <Link to={pages.review + "?" + search}>{t("查看复盘", "Review performance")}</Link>}
  </div>;
}

function Guide({ step, preference, inTicket }: { step: Step; preference: string; inTicket: boolean }) {
  const t = useT();
  const [hidden, setHidden] = useState(() => {
    try { return sessionStorage.getItem(preference) === "1"; } catch { return false; }
  });
  if (hidden) return <button className="restore-tip" type="button" onClick={() => {
    setHidden(false);
    try { sessionStorage.removeItem(preference); } catch { /* Optional per-tab preference. */ }
  }}><IconRoute size={16} aria-hidden />{t("继续练习引导", "Resume practice guide")}</button>;
  const Icon = step.kind === "ready" ? IconRoute : step.kind === "pending" ? IconClock : IconCircleCheck;
  const inline = inTicket && step.kind === "ready";
  return <section className="first-trade" aria-label={t("第一笔练习订单", "First paper trade")}>
    <div className="first-trade-title">
      <Icon size={16} aria-hidden />
      <strong aria-live="polite" aria-atomic="true">{inline ? t("输入数量，核对费用后提交。", "Enter a size and check fees before submitting.") :
        step.kind === "ready" ? t("第一笔练习订单", "First paper trade") :
        step.symbol + " · " + (step.kind === "pending" ? t("待成交", "Pending") : t("已有成交", "Fill recorded"))}</strong>
      <button type="button" aria-label={t("收起练习提示", "Dismiss practice tips")} onClick={() => {
        setHidden(true);
        try { sessionStorage.setItem(preference, "1"); } catch { /* Optional per-tab preference. */ }
      }}><IconX size={15} /></button>
    </div>
    {step.kind === "ready" ?
      !inTicket && <div>{t("进入交易，完成一笔现货委托，再回查成交记录和费用。",
          "Start trading, make a practice spot trade, then check its fill and fees.")}</div> :
      <ReceiptLinks step={step} />}
  </section>;
}

export function FirstTrade({ market }: { market?: Market }) {
  const { portfolio, signedIn, unavailable, walletFailed, checking, busy, stale } = useExchange();
  if (!signedIn || !portfolio || walletFailed || checking || busy) return null;
  const step = progress(portfolio);
  if (!step || (step.kind === "ready" && (unavailable || stale || (market && !market.open)))) return null;
  if (market && step.kind !== "ready" && step.symbol !== market.symbol) return null;
  const preference = firstTradePrefix(portfolio.user.id) + (portfolio.reset_at ?? 0);
  return <Guide key={preference} preference={preference} step={step} inTicket={!!market} />;
}
