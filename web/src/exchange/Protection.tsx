import { useEffect, useRef, useState, type FormEvent } from "react";
import Decimal from "decimal.js";
import { IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { closePreview, validAmount } from "./estimate";
import { remainingDetail } from "./OrderBook";
import { amount } from "./format";
import { useT, type Translate } from "./language";
import type { Market, OpenTrade, Protection } from "./types";

export function protectionError(risk: Protection, m: Market, mark: string, long: boolean, t: Translate) {
  for (const key of ["take_profit", "stop_loss"] as const) {
    const text = risk[key];
    if (!text) continue;
    const above = long === (key === "take_profit");
    if (!validAmount(text, m.precision) || (above ? Number(text) <= Number(mark) : Number(text) >= Number(mark))) {
      const name = key === "take_profit" ? t("止盈价", "Take profit") : t("止损价", "Stop loss");
      return name + (above ? t("须高于参考价 ", " must exceed ") : t("须低于参考价 ", " must be below ")) + amount(mark);
    }
  }
  if (risk.trail_pct && (!validAmount(risk.trail_pct) || Number(risk.trail_pct) >= 100))
    return t("移动比例必须大于 0 且小于 100。", "Trailing percent must be between 0 and 100.");
  return "";
}

export function ProtectionFields({ risk, setRisk, market }: {
  risk: Protection; setRisk: (p: Protection) => void; market: Market;
}) {
  const t = useT();
  return <div className="protection">
    {(["take_profit", "stop_loss", "trail_pct"] as const).map(k => <label key={k} className="input-row">
      <span>{k === "take_profit" ? t("止盈价", "Take profit") : k === "stop_loss" ? t("止损价", "Stop loss") : t("移动止损", "Trailing stop")}</span>
      <input inputMode="decimal" maxLength={16} value={risk[k] ?? ""} placeholder={t("选填", "Optional")}
        onChange={e => setRisk({ ...risk, [k]: e.target.value.trim() || undefined })} />
      <span>{k === "trail_pct" ? "%" : market.quote}</span>
    </label>)}
    <p>{t("按标记价触发，最先触发的一项按盘口市价退出。移动止损跟踪持仓期间的有利价格。",
      "The first trigger uses market depth to exit. Trailing stops track favorable marks.")}</p>
  </div>;
}

export type PositionAction = "close" | "protect" | "margin";

export function PositionDialog({ id, initial, close, suggested }: {
  id: string; initial: PositionAction; close: () => void; suggested?: Protection;
}) {
  const { snapshot, portfolio, run, busy, unavailable, stale } = useExchange();
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const row = portfolio?.active.find(item => item.id === id && item.status === "ACTIVE");
  const m = snapshot?.markets.find(market => market.symbol === row?.symbol);
  const [action, setAction] = useState(initial);
  const [editedSize, setQty] = useState<string>();
  const qty = editedSize ?? (row ? new Decimal(row.quantity).toFixed() : "");
  const [margin, setMargin] = useState("");
  const [risk, setRisk] = useState<Protection>(() => ({
    take_profit: row?.plan?.take_profit, stop_loss: row?.plan?.stop_loss, trail_pct: row?.plan?.trail_pct,
    ...suggested,
  }));
  const [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);
  const validSize = validAmount(qty) && row && new Decimal(qty).lte(row.quantity);
  const detail = m && snapshot?.detail?.symbol === m.symbol ?
    remainingDetail(snapshot.detail, m, portfolio?.matching?.[m.symbol]) : undefined;
  const preview = row && m && snapshot && !stale && !unavailable && validSize && action === "close" ?
    closePreview(row, m, snapshot.rules, qty, row.side === "LONG" ? detail?.book.bids : detail?.book.asks) : undefined;
  const titles = { close: t("平仓", "Close position"), protect: t("止盈止损", "TP / SL"), margin: t("追加保证金", "Add margin") };
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!row || !snapshot || !m || busy || stale || unavailable) return;
    const invalid = action === "close" ? (!validSize ? t("数量不能超过持仓。", "Enter a valid open size.") : "") :
      action === "margin" ? (!validAmount(margin) || Number(margin) > Number(portfolio?.risk?.spendable ?? portfolio?.available) ?
        t("请输入可用余额内的正数。", "Enter a positive amount within the available balance.") : "") :
        protectionError(risk, m, row.mark, row.side === "LONG", t);
    if (invalid) { setError(invalid); return; }
    const common = { id, quoted_at: snapshot.time };
    const outcome = await run(action === "close" ? { ...common, action, quantity: qty } :
      action === "margin" ? { ...common, action, amount: margin } : { ...common, action, ...risk });
    if (outcome !== "rejected") dialog.current?.close();
    else setError(t("请求未完成，请关闭弹窗查看提示和最新流水。", "Close the dialog to check the notice and ledger."));
  }

  return <dialog ref={dialog} className="help-dialog position-dialog" aria-label={titles[action]} onClose={close}
    onClick={e => { if (e.target === dialog.current) dialog.current.close(); }}>
    <div>
      <button className="dialog-close icon-button" aria-label={t("关闭", "Dismiss")} onClick={() => dialog.current?.close()}><IconX size={18} /></button>
      {row && m ? <form onSubmit={submit}>
        <h2>{row.symbol} · {row.leverage}× {row.side === "LONG" ? t("多", "Long") : t("空", "Short")}</h2>
        <div className="order-kinds">{(["close", "protect", "margin"] as const).map(k =>
          k === "margin" && row.margin_mode === "cross" ? null :
            <button type="button" key={k} aria-pressed={action === k} onClick={() => { setError(""); setAction(k); }}>{titles[k]}</button>)}</div>
        <div className="form-row"><span>{t("标记价", "Mark")}</span><b>{amount(row.mark)} {m.quote}</b></div>
        <div className="form-row"><span>{t("当前保证金", "Current margin")}</span><b>{amount(row.collateral)} USDT</b></div>
        {action === "close" && <>
          <label className="input-row"><span>{t("平仓数量", "Close size")}</span>
            <input value={qty} inputMode="decimal" onChange={e => setQty(e.target.value.trim())} /><span>{m.base}</span></label>
          <div className="percentages">{[25, 50, 75, 100].map(value =>
            <button type="button" key={value} onClick={() => setQty(new Decimal(row.quantity).times(value).div(100).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed())}>{value}%</button>)}</div>
          <div className="form-row"><span>{t("预计剩余", "Remaining")}</span><b>{preview ? amount(preview.left.toFixed()) : "—"} {m.base}</b></div>
          {preview && <section className="close-estimate">
            <div className="form-row"><span>{t("预计平仓量", "Est. close size")}</span><b>{amount(preview.filled.toFixed())} {m.base}</b></div>
            <div className="form-row"><span>{t("平仓手续费", "Close fee")}</span><b>{amount(preview.fee.toFixed())} USDT</b></div>
            <div className="form-row"><span>{t("预计净损益", "Est. net P&L")}</span><b>{amount(preview.net.toFixed())} USDT</b></div>
            <small>{preview.depth ? t("按当前盘口估算，实际成交可能变化。", "Based on current depth. Actual fills may vary.") :
              t("按最优报价估算，未考虑深度限制。", "Based on the best quote, before depth limits.")}</small>
          </section>}
        </>}
        {action === "margin" && <>
          <label className="input-row"><span>{t("追加金额", "Increase by")}</span>
            <input value={margin} inputMode="decimal" onChange={e => setMargin(e.target.value.trim())} /><span>USDT</span></label>
          <div className="form-row"><span>{t("可用练习金", "Available")}</span><b>{amount(portfolio?.risk?.spendable ?? portfolio?.available)} USDT</b></div>
        </>}
        {action === "protect" && <>
          <ProtectionFields risk={risk} setRisk={setRisk} market={m} />
          <p>{t("清空后保存可撤销全部保护。修改设置将从当前标记价重新跟踪。", "Save empty fields to remove protection. Editing restarts tracking at the current mark.")}</p>
        </>}
        {error && <div role="alert" className="down">{error}</div>}
        <button className="primary" disabled={busy || unavailable || stale || row.fresh === false}>
          {action === "protect" ? t("保存设置", "Save") : t("确认", "Confirm ") + titles[action]}
        </button>
      </form> : <p>{t("仓位已结算。", "Position already settled.")}</p>}
    </div>
  </dialog>;
}

export function RiskSummary({ trade }: { trade: OpenTrade }) {
  const p = trade.plan;
  if (!p) return null;
  return <small className="risk-summary">
    {p.oco && p.stop_price && <span>OCO</span>}
    {p.take_profit && <span className="up">TP {amount(p.take_profit)}</span>}
    {p.stop_loss && <span className="down">SL {amount(p.stop_loss)}</span>}
    {p.trail_pct && <span>↝ {amount(p.trail_pct)}%</span>}
  </small>;
}
