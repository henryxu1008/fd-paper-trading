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
        {e.collateral && <><dt>{e.product === "options" ? t("权利金", "Premium") : t("初始保证金", "Initial margin")}</dt>
          <dd>{money(e.collateral)}</dd></>}
        {e.price && ["CLOSED", "LIQUIDATED", "EXPIRED"].includes(e.kind) && <>
          <dt>{e.product === "options" ? t("结算价格", "Settlement") : t("平仓价格", "Exit price")}</dt><dd>{price(e.price)}</dd></>}
        {e.fee != null && <><dt>{t("本笔手续费", "Event fee")}</dt><dd>{money(e.fee)}</dd></>}
        {e.realized_pnl != null && <><dt>{t("已实现净损益", "Net realized P&L")}</dt>
          <dd className={tone(e.realized_pnl)}>{money(e.realized_pnl)}</dd></>}
        <dt>{t("可用变动", "Cash change")}</dt><dd className={"entry-change " + tone(e.amount)}>{money(e.amount)}</dd>
        <dt>{t("变动后余额", "Balance after")}</dt><dd>{money(e.balance)}</dd>
      </dl>
      {e.id && <dl className="ledger-ids"><dt>{t("订单编号", "Order ID")}</dt><dd>{e.id}</dd>
        {e.request_id && <><dt>{t("请求编号", "Request ID")}</dt><dd>{e.request_id}</dd></>}</dl>}
    </div>
  </dialog>;
}
