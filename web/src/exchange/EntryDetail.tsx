import { useEffect, useRef } from "react";
import { IconX } from "@tabler/icons-react";
import { amount, pairName, tone, utc } from "./format";
import { useExchange } from "./data";
import { eventLabel, productLabel, sideLabel, useT } from "./language";
import type { Entry } from "./types";

export function EntryDetail({ entry: e, onClose }: { entry: Entry; onClose: () => void }) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const { snapshot } = useExchange();
  const m = snapshot?.markets.find(row => row.symbol === e.symbol);
  const price = (v: string) => amount(v) + (m ? " " + m.quote : "");
  const money = (v: string) => amount(v) + " USDT";
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog className="help-dialog entry-detail" aria-labelledby="entry-title" ref={dialog}
    onClose={onClose} onClick={ev => { if (ev.target === dialog.current) dialog.current.close(); }}>
    <div>
      <button className="dialog-close icon-button" aria-label={t("关闭", "Close")} onClick={() => dialog.current?.close()}>
        <IconX size={19} /></button>
      <h2 id="entry-title">{t(...eventLabel[e.kind])} · #{e.sequence}</h2>
      <p>{utc(e.time, true)} UTC</p>
      <dl>
        {e.product && <><dt>{t("交易产品", "Product")}</dt>
          <dd>{m ? pairName(m) : e.symbol} · {t(...productLabel[e.product])}</dd></>}
        {e.side && <><dt>{t("方向", "Side")}</dt>
          <dd>{t(...sideLabel[e.side])}{e.leverage && " · " + e.leverage + "×"}</dd></>}
        {e.created_at != null && e.time !== e.created_at && <><dt>{t("委托时间 (UTC)", "Placed (UTC)")}</dt>
          <dd>{utc(e.created_at, true)}</dd></>}
        {e.quantity && <><dt>{t("数量", "Quantity")}</dt><dd>{amount(e.quantity)} {m?.base}</dd></>}
        {e.limit_price && <><dt>{t("委托价格", "Limit price")}</dt><dd>{price(e.limit_price)}</dd></>}
        {e.entry_price && <><dt>{e.product === "spot" ? t("成交价格", "Fill price") : t("开仓价格", "Entry price")}</dt>
          <dd>{price(e.entry_price)}</dd></>}
        {e.strike && <><dt>{t("行权价", "Strike")}</dt><dd>{price(e.strike)}</dd></>}
        {e.expires_at && <><dt>{t("到期 (UTC)", "Expiry (UTC)")}</dt><dd>{utc(e.expires_at, true)}</dd></>}
        {e.collateral && <><dt>{e.product === "options" ? t("权利金", "Premium") : t("本笔保证金", "Margin")}</dt>
          <dd>{money(e.collateral)}</dd></>}
        {e.price && ["CLOSED", "LIQUIDATED", "EXPIRED", "PARTIAL_CLOSE", "STOP_LOSS", "TAKE_PROFIT", "TRAILING"].includes(e.kind) && <>
          <dt>{e.product === "options" ? t("结算价格", "Settlement") : t("平仓价格", "Exit price")}</dt><dd>{price(e.price)}</dd></>}
        {e.fee != null && <><dt>{t("本笔手续费", "Event fee")}</dt><dd>{money(e.fee)}</dd></>}
        {e.funding != null && <><dt>{t("资金费", "Funding")}</dt><dd>{money(e.funding)}</dd></>}
        {e.plan?.stop_price && <><dt>{t("触发价", "Stop")}</dt><dd>{price(e.plan.stop_price)}</dd></>}
        {e.plan?.take_profit && <><dt>{t("止盈价", "Take profit")}</dt><dd>{price(e.plan.take_profit)}</dd></>}
        {e.plan?.stop_loss && <><dt>{t("止损价", "Stop loss")}</dt><dd>{price(e.plan.stop_loss)}</dd></>}
        {e.plan?.trail_pct && <><dt>{t("移动止损", "Trailing stop")}</dt><dd>{e.plan.trail_pct}%</dd></>}
        {e.realized_pnl != null && <><dt>{t("已实现净损益", "Net realized P&L")}</dt>
          <dd className={tone(e.realized_pnl)}>{money(e.realized_pnl)}</dd></>}
        <dt>{t("可用变动", "Cash change")}</dt><dd className={"entry-change " + tone(e.amount)}>{money(e.amount)}</dd>
        <dt>{t("变动后余额", "Balance after")}</dt><dd>{money(e.balance)}</dd>
      </dl>
      {!!e.fills?.length && <details className="fill-details">
        <summary>{t("逐档成交", "Depth fills")} · {e.fills.length}</summary>
        <dl>{e.fills.map((level, index) => <div key={index}>
          <dt>{price(level.price)}</dt><dd>{amount(level.quantity)} {m?.base}</dd>
        </div>)}</dl>
      </details>}
      {e.id && <dl className="ledger-ids"><dt>{t("订单编号", "Order ID")}</dt><dd>{e.id}</dd>
        {e.parent_id && <><dt>{t("原委托", "Original order")}</dt><dd>{e.parent_id}</dd></>}
        {e.request_id && <><dt>{t("请求编号", "Request ID")}</dt><dd>{e.request_id}</dd></>}</dl>}
    </div>
  </dialog>;
}
