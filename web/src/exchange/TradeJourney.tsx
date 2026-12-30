import { useState } from "react";
import { Link } from "react-router-dom";
import { IconBook2, IconChecklist, IconHistory, IconReportAnalytics } from "@tabler/icons-react";
import { useHotkeys } from "react-hotkeys-hook";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { pairName } from "./format";
import { useT } from "./language";
import { pages } from "./routes";
import { shortcutBlocked } from "./ticketDraft";
import type { Market, Product } from "./types";

type Props = { market: Market; product: Product; openOrders: () => void; goToTicket: () => void };

export default function TradeJourney({ market, product, openOrders, goToTicket }: Props) {
  const t = useT();
  const { portfolio, walletFailed } = useExchange();
  const [guide, show] = useState(false);
  const spot = product === "spot";
  const count = walletFailed ? undefined : portfolio?.active.filter(row =>
    row.symbol === market.symbol && (product === "options" ?
      row.product === product && row.status === "ACTIVE" : row.status === "PENDING")).length;
  const filters = "?" + new URLSearchParams({ symbol: market.symbol, product, source: "manual" });
  const review = pages.review + filters;
  const openGuide = () => show(true);
  useHotkeys("shift+j,shift+i", event => {
    if (shortcutBlocked(event)) return;
    if (event.code === "KeyJ") openOrders();
    if (spot && event.code === "KeyI") openGuide();
  });
  return <>
    <nav className="trade-journey" aria-label={t("交易快捷操作", "Trading shortcuts")}>
      <button type="button" onClick={openOrders} aria-keyshortcuts="Shift+J">
        <IconChecklist size={16} aria-hidden />{product === "options" ? t("期权持仓", "Options") : t("当前挂单", "Pair orders")}
        {count != null && <b className={count ? "gold" : undefined}>{count}</b>}
      </button>
      <Link to={pages.orders + filters}><IconHistory size={16} aria-hidden />{t("委托记录", "Order history")}</Link>
      <Link to={review}><IconReportAnalytics size={16} aria-hidden />{t("盈亏复盘", "Review P&L")}</Link>
      {spot && <Link to={pages.quick + "/" + market.symbol}>{t("快捷交易", "Quick trade")}</Link>}
      {spot && <button type="button" onClick={openGuide} aria-haspopup="dialog" aria-keyshortcuts="Shift+I">
        <IconBook2 size={16} aria-hidden />{t("练习指南", "Guide")}</button>}
    </nav>
    {guide && <Dialog title={t("现货练习指南", "Spot practice guide")} close={() => show(false)}>
      <div className="practice-steps">
        <strong>{pairName(market)} · {t("模拟交易", "Paper trading")}</strong>
        <ol>
          <li><h3>{t("核对价格和数量", "Check price and size")}</h3>
            <p>{t("市价单按可用盘口成交，余量取消。限价单可以等待更合适的价格。提交前核对手续费和预计占用。",
              "Market orders fill against available depth and cancel any remainder. A limit can wait for a better price. Check fees and funds before submitting.")}</p>
            <button className="outline" onClick={() => { show(false); goToTicket(); }}>
              {t("定位下单面板", "Go to order panel")}</button></li>
          <li><h3>{t("管理挂单", "Manage open orders")}</h3>
            <p>{t("挂单会冻结资金或持仓。普通 GTC 限价单可以修改价格或剩余量。撤单只释放未成交部分。",
                "Open orders reserve funds or holdings. Regular GTC limits allow a new price or remaining size. Cancellation releases only the unfilled portion.")}</p>
            <button className="outline" onClick={() => { show(false); openOrders(); }}>
              {t("查看当前委托", "See open orders")}</button></li>
          <li><h3>{t("核对成交与费用", "Check fills and fees")}</h3>
            <p>{t("以订单详情中的成交和流水为准。复盘按 UTC 日期汇总此交易对的自主现货交易。",
              "Check fills and ledger events in order details. Review groups your manual spot trades on this pair by UTC day.")}</p>
            <Link className="outline" to={review}>{t("盈亏复盘", "Review P&L")}</Link></li>
        </ol>
      </div>
    </Dialog>}
  </>;
}
