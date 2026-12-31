import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { IconChevronsRight } from "@tabler/icons-react";
import { useSwipeable } from "react-swipeable";
import { Dialog } from "./Dialog";
import { utc } from "./format";
import { mobileText } from "./locales/mobile";
import { productLabel, sideLabel, useT } from "./language";
import type { LegacyOrder } from "./types";
import "./device.css";

export type Prepared = {
  command: { action: "place"; order: LegacyOrder };
  cash: string;
  price: string;
  owner: string;
  terms?: string;
  sizeInput?: string;
  ratio?: string;
  reservedAsset?: string;
  fee?: string;
  liquidation?: string | null;
  dynamic?: boolean;
  strike?: string;
};

export function SellReservation({ quantity, asset }: { quantity: string; asset: string }) {
  const t = useT();
  return <>
    <div><dt>{t("冻结数量", "Reserved size")}</dt><dd>{quantity || "—"} {asset}</dd></div>
    <div><dt>{t("提交时到账", "Proceeds at submission")}</dt><dd>0 USDT</dd></div>
  </>;
}

export function SwipeRail({ disabled, open }: { disabled: boolean; open: () => void }) {
  const w = mobileText(useT());
  const [progress, set] = useState(0);
  const cancelled = useRef(false);
  const gestures = useSwipeable({
    delta: 10, swipeDuration: 2200,
    onSwiping: e => set(cancelled.current || disabled ? 0 : Math.max(0, Math.min(120, e.deltaX))),
    onSwipedRight: e => {
      if (!disabled && !cancelled.current && e.deltaX >= 86 && e.absY < 36 && e.absX > 3 * e.absY) open();
    },
    onTouchEndOrOnMouseUp: () => set(0),
  });
  return <div {...gestures} className="swipe-rail" aria-hidden="true" data-disabled={disabled}
    onTouchStartCapture={e => { cancelled.current = e.touches.length !== 1; }}
    onTouchMoveCapture={e => { if (e.touches.length !== 1) cancelled.current = true; }}
    onTouchCancel={() => { cancelled.current = true; set(0); }}>
    <IconChevronsRight size={22} style={{ transform: "translateX(" + progress + "px)" }} />
    {w("swipePlace")}
  </div>;
}

export function Preview({ value, now, close, confirm, refresh }: {
  value: Prepared; refresh?: () => void; now: number; close: () => void; confirm: () => void;
}) {
  const t = useT(), w = mobileText(t);
  const description = useId();
  const [expired, setExpired] = useState(false);
  const sent = useRef(false);
  const order = value.command.order;
  const inWindow = now >= order.quoted_at && now - order.quoted_at <= 12;
  const valid = !expired && inWindow;
  useEffect(() => {
    // A later clock correction must not revive a preview already seen to expire.
    if (!inWindow) setExpired(true);
  }, [inWindow]);
  useEffect(() => {
    const expire = () => setExpired(true);
    const timer = window.setTimeout(expire, 12000);
    document.addEventListener("visibilitychange", expire);
    window.addEventListener("pagehide", expire);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", expire);
      window.removeEventListener("pagehide", expire);
    };
  }, []);
  const terms = order.product === "options" ? [order.duration + " s",
    order.offset_ticks ? t("行权价偏移", "Strike offset") + " " + order.offset_ticks : t("平值", "At the money")] : [
    value.reservedAsset ? t("等待触发", "Awaiting trigger") :
      order.limit_price ? t("限价", "Limit") + " " + order.limit_price : t("市价", "Market"),
    order.stop_price && t("触发价", "Trigger price") + " " + order.stop_price,
    order.take_profit && t("止盈", "Take profit") + " " + order.take_profit,
    order.stop_loss && t("止损", "Stop loss") + " " + order.stop_loss,
    order.trail_pct && t("移动止损", "Trailing stop") + " " + order.trail_pct + "%",
    ...(order.product === "futures" ? [order.leverage + "×",
      order.margin_mode === "cross" ? t("全仓", "Cross") : t("逐仓", "Isolated"),
      order.position_mode === "one_way" ? t("单向", "One-way") : t("双向", "Hedge")] : [
      order.oco && "OCO", order.time_in_force, order.post_only && "Post Only",
      order.queue && t("估算盘口排队", "Simulate queue"), order.display_quantity && t("冰山委托", "Iceberg") + " " + order.display_quantity,
      order.twap_slices && "TWAP " + order.twap_slices + " × " + order.twap_interval + " s",
    ]),
  ];
  return createPortal(<Dialog title={w("preview")} describedBy={description} close={close}>
    <div className="swipe-preview">
      <strong id={description}>{order.symbol} · {t(...productLabel[order.product])} · {t(...sideLabel[order.side])}
        <span className="sr-only"> · {t("数量", "Quantity")} {order.quantity} · {t("标记价", "Mark price")} {value.price}</span>
      </strong>
      <dl>
        <div><dt>{t("数量", "Quantity")}</dt><dd>{order.quantity}</dd></div>
        <div><dt>{t("标记价", "Mark price")}</dt><dd>{value.price}</dd></div>
        <div><dt>{w("terms")}</dt><dd>{terms.filter(Boolean).join(" · ")}</dd></div>
        {value.strike && <div><dt>{t("预计行权价", "Est. strike")}</dt><dd>{value.strike}</dd></div>}
        {order.product === "options" && order.max_premium &&
          <div><dt>{t("权利金预算", "Max premium")}</dt><dd>{order.max_premium} USDT</dd></div>}
        {value.fee && <div><dt>{t("预计手续费", "Est. fee")}</dt><dd>{value.fee} USDT</dd></div>}
        {(value.dynamic || value.liquidation !== undefined) &&
          <div><dt>{t("预计强平价", "Est. liquidation")}</dt><dd>{value.dynamic ?
            t("随全仓风险变化", "Varies with cross risk") : value.liquidation ?? "—"}</dd></div>}
        {value.reservedAsset ? <SellReservation quantity={order.quantity} asset={value.reservedAsset} /> :
          <div><dt>{order.product === "spot" && order.side === "SELL" ? t("预计到账", "Est. proceeds")
            : order.product === "options" ? t("预计权利金", "Est. premium") : t("预计占用", "Est. required")}</dt><dd>{value.cash} USDT</dd></div>}
        <div><dt>{w("quote")}</dt><dd>{utc(order.quoted_at)} UTC</dd></div>
      </dl>
      {value.sizeInput && order.product === "futures" && <p>
        {t("按预览数量提交，实际保证金和手续费随成交价变化。", "The reviewed quantity is fixed. Margin and fees depend on the fill price.")}
      </p>}
      {value.terms && <p className="gold">{t("高杠杆会放大亏损，请核对强平风险。", "High leverage amplifies losses. Review liquidation risk.")}</p>}
      {value.ratio && <p>{t("全仓风险率 · 假设成交后", "Cross risk · if filled")} {value.ratio}%</p>}
      <p role="status">{valid ? w(value.reservedAsset ? "protective" : "estimate") : w("expired")}</p>
      {refresh && valid ? <button type="button" className="primary" onClick={refresh}>
        {t("行情已变动，重新预览", "Quote changed. Refresh preview")}</button> :
      <button type="button" className="primary" disabled={!valid} onClick={() => {
        if (valid && !sent.current && !document.hidden) {
          sent.current = true;
          confirm();
        }
      }}>{w("confirm")}</button>}
    </div>
  </Dialog>, document.body);
}
