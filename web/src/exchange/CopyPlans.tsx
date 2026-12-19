import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import Decimal from "decimal.js";
import { useExchange } from "./data";
import { validAmount } from "./estimate";
import { amount, signed, tone, utc } from "./format";
import { useT } from "./language";
import { Dialog } from "./Dialog";
import type { CopyPlan } from "./types";

export const displayName = (id: string) => id.charAt(0).toUpperCase() + id.slice(1);

export function CopySetup({ leader, symbol, position, close }: {
  leader: string; symbol: string; position: string; close: () => void;
}) {
  const t = useT();
  const { portfolio, snapshot, busy, stale, unavailable, run, actionError } = useExchange();
  const [budget, setBudget] = useState("");
  const [fixed, setFixed] = useState("");
  const [mode, setMode] = useState<"ratio" | "fixed">("ratio");
  const [stop, setStop] = useState("");
  const [take, setTake] = useState("");
  const [mirror, setMirror] = useState(false);
  const [failed, setFailed] = useState(false);
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  const available = portfolio?.available ?? "0";
  const validBudget = validAmount(budget) && new Decimal(budget).gte(10) && new Decimal(budget).lte(available);
  const valid = validBudget && (mode === "ratio" || (validAmount(fixed) && new Decimal(fixed).gte(1) && new Decimal(fixed).lte(budget))) &&
    (!stop || (validAmount(stop) && Number(stop) < 100)) && (!take || validAmount(take));
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || !snapshot || busy || unavailable || stale || !market?.open) return;
    const ok = await run({ action: "copy_start", leader, budget, quoted_at: snapshot.time, mirror,
      fixed: mode === "fixed" ? fixed : undefined, stop_pct: stop || undefined, take_pct: take || undefined });
    if (ok) close();
    else setFailed(true);
  }
  return <Dialog title={t("自动跟单", "Auto copy") + " · " + displayName(leader)} close={close}>
    <form className="money-form" onSubmit={submit}>
      <div className="form-row"><b>{symbol}</b><span>{t("可用", "Available")} {amount(available)} USDT</span></div>
      <label className="input-row"><span>{t("跟单预算", "Budget")}</span>
        <input inputMode="decimal" value={budget} placeholder={t("至少 10", "Min. 10")} maxLength={16}
          onChange={e => setBudget(e.target.value.trim())} /><span>USDT</span></label>
      <div className="money-switch">
        <button type="button" aria-pressed={mode === "ratio"} onClick={() => setMode("ratio")}>{t("按比例", "Proportional")}</button>
        <button type="button" aria-pressed={mode === "fixed"} onClick={() => setMode("fixed")}>{t("固定金额", "Fixed amount")}</button>
      </div>
      {mode === "fixed" ? <label className="input-row"><span>{t("每笔上限", "Per buy")}</span>
        <input inputMode="decimal" value={fixed} maxLength={16} onChange={e => setFixed(e.target.value.trim())} />
        <span>USDT</span></label> :
        <p>{t("跟随数量按预算占示例初始 10,000 USDT 的比例计算。", "Buy size scales with your share of the example’s 10,000 USDT starting equity.")}
          {validBudget && <b> {amount(new Decimal(budget).div(100).toFixed())}%</b>}</p>}
      <div className="risk-pair">
        <label className="input-row"><span>{t("止损", "Loss cut")}</span>
          <input inputMode="decimal" placeholder={t("选填", "Optional")} value={stop} onChange={e => setStop(e.target.value.trim())} /><span>%</span></label>
        <label className="input-row"><span>{t("止盈", "Profit")}</span>
          <input inputMode="decimal" placeholder={t("选填", "Optional")} value={take} onChange={e => setTake(e.target.value.trim())} /><span>%</span></label>
      </div>
      <p>{t("按计划总盈亏占初始预算的比例触发退出。暂停跟单期间仍会执行保护。", "Exit at the selected gain or loss on the plan budget. Protection continues during a pause.")}</p>
      {Number(position) > 0 && <label className="mirror"><input type="checkbox" checked={mirror} onChange={e => setMirror(e.target.checked)} />
        {t("现在同步已有持仓", "Copy the current position now")} · {amount(position)} {market?.base} {t("（示例仓位）", "(leader size)")}</label>}
      <p>{t("启用后从交易账户划出预算，仅使用该计划资金按现货盘口模拟成交。每 4 小时跟随收盘信号，买入上限含手续费。",
        "Enabling sets aside this budget for simulated spot fills. Follow 4h closes. Buy limits include fees.")}</p>
      {!!budget && !valid && <p className="down" role="alert">{t("预算至少 10 且不超过可用额，每笔至少 1 且不超过预算，止损比例须小于 100%。", "Check the budget, buy limit and positive percentages. Loss cut must be below 100%.")}</p>}
      {failed && <p className="down" role="alert">{actionError || t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
      <button className="primary" disabled={!valid || busy || stale || unavailable || !market?.open}>
        {mirror ? t("启用并模拟买入", "Enable and buy") : t("启用自动跟单", "Enable auto copy")}
      </button>
    </form>
  </Dialog>;
}

export function CopyPlans({ plans }: { plans: CopyPlan[] }) {
  const t = useT();
  const { busy, run, unavailable } = useExchange();
  const [exit, setExit] = useState<string>();
  const current = plans.find(p => p.id === exit);
  const states = { RUNNING: t("跟单中", "Running"), PAUSED: t("已暂停", "Paused"),
    SELLING: t("卖出中", "Selling"), EXITING: t("结算中", "Exiting") };
  return <div className="copy-plans">
    {plans.map(p => <article key={p.id} className="panel copy-row">
      <div className="copy-name">
        <Link to={"/trade/" + p.symbol}>{displayName(p.leader)} · {p.symbol}</Link>
        <span className={p.status === "RUNNING" ? "up" : ""}>{states[p.status]}</span>
        <small>{p.fixed ? t("每笔上限 ", "Per buy ") + amount(p.fixed) : t("按比例", "Proportional")}
          {p.stop_pct && " · SL " + amount(p.stop_pct) + "%"}{p.take_pct && " · TP " + amount(p.take_pct) + "%"}</small>
      </div>
      <dl>
        <div><dt>{t("计划权益 / 预算", "Equity / budget")}</dt><dd>{amount(p.equity)} / {amount(p.budget)}</dd></div>
        <div><dt>{t("净损益", "Net P&L")}</dt><dd className={tone(p.pnl)}>{signed(p.pnl, 4)}</dd></div>
        <div><dt>{t("持仓量 / 均价", "Size / avg.")}</dt><dd>{amount(p.quantity)} / {amount(p.avg_price)}</dd></div>
        <div><dt>{t("剩余资金", "Cash")}</dt><dd>{amount(p.cash)}</dd></div>
        <div><dt>{t("成交 / 手续费", "Fills / fees")}</dt><dd>{p.fills} / {amount(p.fees)}</dd></div>
      </dl>
      <div className="copy-actions">
        {["RUNNING", "PAUSED"].includes(p.status) && <button className="outline" disabled={busy || unavailable}
          onClick={() => void run({ action: "copy_control", id: p.id, operation: p.status === "RUNNING" ? "pause" : "resume" })}>
          {p.status === "RUNNING" ? t("暂停", "Pause") : t("恢复", "Resume")}</button>}
        {p.status !== "EXITING" && <button disabled={busy || unavailable} className="outline down"
          onClick={() => setExit(p.id)}>{t("结束跟单", "Stop copying")}</button>}
      </div>
      <div className="copy-foot"><small>{t("已处理至", "Processed through")} {utc(p.last_bar, true)} UTC
        {!p.fresh && t(" · 等待新报价", " · Waiting for a quote")}
        {p.reason === "TOO_SMALL" && t(" · 余额或下单量不足", " · Insufficient balance or size")}
        {p.reason === "NO_DEPTH" && t(" · 深度不足", " · Insufficient depth")}</small>
        <Link to={"/wallet?tab=history&section=copy&leader=" + p.leader}>{t("跟单流水", "View fills")} →</Link>
      </div>
    </article>)}
    {current && <Dialog title={t("结束跟单", "Stop copying") + " · " + displayName(current.leader)} close={() => setExit(undefined)}>
      <div className="money-form">
        <p>{t("停止跟随新信号。系统将按盘口卖出本计划持仓，全部成交后把剩余资金转回交易账户。报价过期或深度不足时会等待下一次有效报价。",
          "Stop new signals, sell only this plan’s inventory and return cash after all fills. Stale or insufficient depth delays settlement.")}</p>
        <div className="form-row">{t("当前计划权益", "Plan equity")}<b>{amount(current.equity)} USDT</b></div>
        <button disabled={busy || unavailable} className="primary" onClick={async () => {
          if (await run({ action: "copy_control", id: current.id, operation: "stop" })) setExit(undefined);
        }}>{t("确认结束跟单", "Confirm exit")}</button>
      </div>
    </Dialog>}
  </div>;
}
