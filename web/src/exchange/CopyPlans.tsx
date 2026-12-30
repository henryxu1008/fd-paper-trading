import { fillText } from "./locales/fillChannels";
import { CopyPerformance } from "./CopyPerformance";
import { useSiteText } from "./TrialProvider";
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import Decimal from "decimal.js";
import { useExchange } from "./data";
import { validAmount } from "./estimate";
import { amount, signed, tone, utc } from "./format";
import { useT } from "./language";
import { automationText } from "./locales/automation";
import { Dialog } from "./Dialog";
import { AttributionDialog } from "./CommunityEvidence";
import { evidenceText } from "./locales/evidence";
import { BotLadder } from "./BotLadder";
import { PlanDiagnostics } from "./PlanDiagnostics";
import { strategySummary } from "./strategyLabels";
import type { CopyPlan, StrategySpec } from "./types";

export const displayName = (id: string) => id.charAt(0).toUpperCase() + id.slice(1);

type Setup = { close: (started?: boolean) => void } & (
  | { origin: "strategy"; spec: StrategySpec; position: string; expires: number }
  | { origin: "trader"; id: string; alias: string; symbol: string; holding: boolean }
  | { origin: "copy"; leader: string; symbol: string; position: string }
);

export function CopySetup(props: Setup) {
  const t = useT();
  const { portfolio, snapshot, busy, checking, stale, unavailable, run, actionError } = useExchange();
  const own = props.origin === "strategy";
  const trader = props.origin === "trader";
  const symbol = own ? props.spec.symbol : props.symbol;
  const name = own ? strategySummary(props.spec.template, props.spec.params, t)
    : trader ? props.alias : displayName(props.leader);
  const holding = trader ? props.holding : Number(props.position) > 0;
  const [budget, setBudget] = useState(own ? props.spec.budget : "");
  const [fixed, setFixed] = useState("");
  const [mode, setMode] = useState<"ratio" | "fixed">("ratio");
  const [stop, setStop] = useState("");
  const [take, setTake] = useState("");
  const [mirror, setMirror] = useState(false);
  const [failed, setFailed] = useState(false);
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  const available = portfolio?.risk?.spendable ?? portfolio?.available ?? "0";
  const validBudget = validAmount(budget) && new Decimal(budget).gte(10) && new Decimal(budget).lte(available);
  const capped = trader || mode === "fixed";
  const expired = own && snapshot && snapshot.time >= props.expires;
  const valid = !expired && validBudget && (!capped || (validAmount(fixed) && new Decimal(fixed).gte(1) && new Decimal(fixed).lte(budget))) &&
    (!stop || (validAmount(stop) && Number(stop) < 100)) && (!take || validAmount(take));
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || !snapshot || busy || unavailable || stale || !market?.open) return;
    const common = { budget, quoted_at: snapshot.time, mirror, stop_pct: stop || undefined, take_pct: take || undefined };
    const outcome = await run(own ? { action: "strategy_start", ...props.spec, ...common }
      : trader ? { action: "trader_copy", id: props.id, fixed, ...common }
      : { action: "copy_start", leader: props.leader, fixed: capped ? fixed : undefined, ...common });
    if (outcome !== "rejected") props.close(outcome === "confirmed");
    else setFailed(true);
  }
  const title = own ? t("启动策略", "Start strategy") : t("自动跟单", "Auto copy");
  return <Dialog title={title + " · " + name} close={() => props.close()} busy={busy && !checking}>
    <form className="money-form" onSubmit={submit}>
      <div className="form-row"><b>{symbol}</b><span>{t("可用", "Available")} {amount(available)} USDT</span></div>
      {own ? <>
        <div className="form-row">{t("策略预算", "Strategy budget")}<b>{amount(budget)} USDT</b></div>
        <div className="form-row">{t("每次买入", "Buy size")}<b>{amount(props.spec.params.quantity)} {market?.base}</b></div>
      </> : <label className="input-row"><span>{t("跟单预算", "Budget")}</span>
        <input inputMode="decimal" value={budget} placeholder={t("至少 10", "Min. 10")} maxLength={16}
          onChange={e => setBudget(e.target.value.trim())} /><span>USDT</span></label>}
      {props.origin === "copy" && <div className="money-switch">
        <button type="button" aria-pressed={mode === "ratio"} onClick={() => setMode("ratio")}>{t("按比例", "Proportional")}</button>
        <button type="button" aria-pressed={mode === "fixed"} onClick={() => setMode("fixed")}>{t("固定金额", "Fixed amount")}</button>
      </div>}
      {capped ? <label className="input-row"><span>{t("每笔上限", "Per buy")}</span>
        <input inputMode="decimal" value={fixed} maxLength={16} onChange={e => setFixed(e.target.value.trim())} />
        <span>USDT</span></label> :
        !own && <p>{t("跟随数量按预算占示例初始 10,000 USDT 的比例计算。", "Buy size scales with your share of the example’s 10,000 USDT starting equity.")}
          {validBudget && <b> {amount(new Decimal(budget).div(100).toFixed())}%</b>}</p>}
      <div className="risk-pair">
        <label className="input-row"><span>{t("止损", "Loss cut")}</span>
          <input inputMode="decimal" placeholder={t("选填", "Optional")} value={stop} onChange={e => setStop(e.target.value.trim())} /><span>%</span></label>
        <label className="input-row"><span>{t("止盈", "Profit")}</span>
          <input inputMode="decimal" placeholder={t("选填", "Optional")} value={take} onChange={e => setTake(e.target.value.trim())} /><span>%</span></label>
      </div>
      <p>{t("按计划总盈亏占初始预算的比例触发退出。暂停期间仍会执行保护。", "Exit at the selected gain or loss on the plan budget. Protection continues during a pause.")}</p>
      {holding && <label className="mirror"><input type="checkbox" checked={mirror} onChange={e => setMirror(e.target.checked)} />
        {t("现在同步已有持仓", "Copy the current position now")}
        {!trader && <> · {amount(props.position)} {market?.base} {own ? t("（回测仓位）", "(backtest size)") : t("（示例仓位）", "(leader size)")}</>}</label>}
      {trader && <p>{t("只跟随公开策略。交易员撤下策略、暂停、结束或账户停用后，跟单计划将按可用盘口退出。",
        "Only this published strategy is copied. Withdrawing, pausing, ending or disabling its source triggers an exit at available quotes.")}</p>}
      <p>{t("启用后从交易账户划出预算，仅使用该计划资金按现货盘口模拟成交。每 4 小时跟随收盘信号，买入上限含手续费。",
        "Enabling sets aside this budget for simulated spot fills. Follow 4h closes. Buy limits include fees.")}</p>
      {expired ? <p className="down" role="alert">{t("已有新收盘价，请重新回测。", "A new bar has closed. Run the backtest again.")}</p>
        : !!budget && (!capped || !!fixed) && !valid && <p className="down" role="alert">{t("预算至少 10 且不超过可用额，每笔至少 1 且不超过预算，止损比例须小于 100%。", "Check the budget, buy limit and positive percentages. Loss cut must be below 100%.")}</p>}
      {failed && <p className="down" role="alert">{actionError || t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
      <button className="primary" disabled={!valid || busy || stale || unavailable || !market?.open}>
        {mirror ? t("启用并模拟买入", "Enable and buy") : own ? t("确认启动策略", "Confirm strategy") : t("启用自动跟单", "Enable auto copy")}
      </button>
    </form>
  </Dialog>;
}

type Operation = "publish" | "unpublish" | "pause" | "stop";

function ManagePlan({ plan, operation, close }: { plan: CopyPlan; operation: Operation; close: () => void }) {
  const site = useSiteText();
  const t = useT();
  const { busy, checking, unavailable, run, actionError } = useExchange();
  const [alias, setAlias] = useState("");
  const [performance, setPerformance] = useState(false);
  const [failed, setFailed] = useState(false);
  const own = plan.origin === "strategy" || plan.origin === "bot";
  const joining = operation === "publish";
  const valid = !joining || /^[a-zA-Z0-9_]{3,20}$/.test(alias);
  const titles = {
    publish: t("交易员入驻", "Become a trader"), unpublish: t("撤下策略", "Unpublish"),
    pause: t("暂停策略", "Pause strategy"), stop: own ? t("结束策略", "Stop strategy") : t("结束跟单", "Stop copying"),
  };
  const confirm = {
    publish: t("确认公开策略", "Publish strategy"), unpublish: t("确认撤下", "Confirm removal"),
    pause: t("确认暂停", "Confirm pause"), stop: own ? t("确认结束策略", "Confirm exit") : t("确认结束跟单", "Confirm exit"),
  };
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid || busy || unavailable) return;
    const id = plan.id;
    const outcome = await run(operation === "publish" ? { action: "strategy_publish", id, alias, share_performance: performance }
      : operation === "unpublish" ? { action: "strategy_unpublish", id }
      : { action: "copy_control", id, operation });
    if (outcome !== "rejected") close();
    else setFailed(true);
  }
  return <Dialog title={titles[operation] + " · " + (plan.alias || (own ? plan.symbol : displayName(plan.leader)))}
    busy={busy && !checking} close={close}>
    <form className="money-form" onSubmit={submit}>
      {own && plan.template && plan.params && <strong>{strategySummary(plan.template, plan.params, t)} · {plan.symbol}</strong>}
      {joining && <>
        <p>{site?.("publish") ?? t("本机其他用户可以跟单，并查看别名、交易对、指标参数、运行时间、是否持仓和跟单人数。",
          "Local users can copy this strategy and see your alias, market, indicators, start time, position status and follower count.")}</p>
        <label className="input-row"><span>{t("公开别名", "Public alias")}</span>
          <input autoComplete="off" value={alias} maxLength={20} onChange={e => setAlias(e.target.value.trim())} />
        </label>
        <p>{t("使用 3 至 20 个字母、数字或下划线。不要填写真实身份信息。",
          "Use 3–20 letters, digits or underscores. Do not enter identifying information.")}</p>
        <label className="mirror">
          <input type="checkbox" checked={performance} disabled={busy} onChange={e => setPerformance(e.target.checked)} />
          {t("公开模拟绩效（可选）", "Share simulated performance (optional)")}
        </label>
        <p>{evidenceText(t)("consent")}</p>
      </>}
      {operation === "unpublish" && <p>{t("你自己的策略会继续运行。", "Your own strategy will keep running.")}</p>}
      {own && (joining || plan.publication_id) && <p>{t("撤下、暂停或结束公开策略会让所有跟单计划退出。恢复策略后需重新发布。",
        "Removing, pausing or ending a published strategy makes all followers exit. Publish again after resuming.")}</p>}
      {operation === "stop" && <>
        <p>{plan.channel ? fillText(t)("closingText") : t("停止跟随新信号。系统将按盘口卖出本计划持仓，全部成交后把剩余资金转回交易账户。报价过期或深度不足时会等待下一次有效报价。",
          "Stop new signals, sell only this plan’s inventory and return cash after all fills. Stale or insufficient depth delays settlement.")}</p>
        <div className="form-row">{t("当前计划权益", "Plan equity")}<b>{amount(plan.equity)} USDT</b></div>
      </>}
      {failed && <p className="down" role="alert">{actionError || t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
      <button disabled={!valid || busy || unavailable} className="primary">{confirm[operation]}</button>
    </form>
  </Dialog>;
}

export function CopyPlans({ plans }: { plans: CopyPlan[] }) {
  const t = useT();
  const { busy, run, unavailable, portfolio } = useExchange();
  const [selected, setSelected] = useState<{ id: string; operation: Operation }>();
  const [inspected, setInspected] = useState<string>();
  const attribution = plans.find(p => p.origin === "trader" && p.id === inspected);
  const current = plans.find(p => p.id === selected?.id);
  const states = { RUNNING: t("跟单中", "Running"), PAUSED: t("已暂停", "Paused"),
    SELLING: t("卖出中", "Selling"), EXITING: t("结算中", "Exiting") };
  return <div className="copy-plans">
    {plans.map(p => {
      const own = p.origin === "strategy";
      const bot = p.bot_settings;
      const name = bot ? (bot.bot === "grid" ? t("现货网格", "Spot grid") : t("定额定投", "Recurring buy"))
        : own ? (p.alias || t("私人策略", "Private strategy")) : p.alias || displayName(p.leader);
      const manage = (operation: Operation) => setSelected({ id: p.id, operation });
      const running = p.status === "RUNNING";
      return <article key={p.id} className="panel copy-row">
        <div className="copy-name">
          <Link to={(p.channel?.product === "futures" ? "/futures/" : "/trade/") + p.symbol}>{name} · {p.symbol}</Link>
          <span className={running ? "up" : ""}>{running && (own || bot) ? t("运行中", "Running") : states[p.status]}
            {own && p.publication_id && " · " + t("已公开", "Published")}</span>
          {p.channel && <small>{fillText(t)("title")} · {p.channel.product === "spot" ? t("现货", "Spot") : t("逐仓", "Isolated") + " " + p.channel.leverage + "×"}</small>}
          {p.template && p.params && <small>{strategySummary(p.template, p.params, t)}</small>}
          {bot && <small>{bot.bot === "grid"
            ? amount(bot.lower) + " – " + amount(bot.upper) + " · " + bot.count + " " + t("格", "grids")
            : t("买入间隔", "Buy interval") + " " + bot.interval_bars * 4 + "h"}</small>}
          <small>{own ? t("每次买入", "Buy size") + " " + amount(p.params?.quantity)
            : p.fixed ? t("每笔上限 ", "Per buy ") + amount(p.fixed) : t("按比例", "Proportional")}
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
          {p.origin === "trader" && portfolio && <button type="button" className="outline" onClick={() => setInspected(p.id)}>
            {evidenceText(t)("copy")}
          </button>}
          {own && running && <button className="outline" disabled={busy || unavailable}
            onClick={() => manage(p.publication_id ? "unpublish" : "publish")}>
            {p.publication_id ? t("撤下策略", "Unpublish") : t("交易员入驻", "Become a trader")}</button>}
          {(running || p.status === "PAUSED") && <button className="outline" disabled={busy || unavailable}
            onClick={() => own && running && p.publication_id ? manage("pause") :
              void run({ action: "copy_control", id: p.id, operation: running ? "pause" : "resume" })}>
            {running ? t("暂停", "Pause") : t("恢复", "Resume")}</button>}
          {p.status !== "EXITING" && <button disabled={busy || unavailable} className="outline down"
            onClick={() => manage("stop")}>{own || bot ? t("结束策略", "Stop strategy") : t("结束跟单", "Stop copying")}</button>}
        </div>
        {!own && !bot && <CopyPerformance plan={p} />}
        <PlanDiagnostics history={p.diagnostics} />
        {!!p.grid?.length && <details className="bot-levels">
          <summary>{t("查看网格", "View grid")}</summary><BotLadder rows={p.grid} />
        </details>}
        <div className="copy-foot"><small>{p.channel ? p.channel.last_signal ? fillText(t)("later") + " " + utc(p.channel.last_signal, true) : t("启动时间", "Started") + " " + utc(p.started_at, true) : p.next_at ? t("下次定投", "Next buy") + " " + utc(p.next_at, true) :
          bot ? t("启动时间", "Started") + " " + utc(p.started_at, true) : t("已处理至", "Processed through") + " " + utc(p.last_bar, true)} UTC
          {p.channel?.closing && " · " + fillText(t)("closing")}
          {!p.fresh && t(" · 等待新报价", " · Waiting for a quote")}
          {p.reason === "TOO_SMALL" && t(" · 余额或下单量不足", " · Insufficient balance or size")}
          {p.reason === "NO_DEPTH" && t(" · 深度不足", " · Insufficient depth")}
          {p.reason === "SOURCE_ENDED" && t(" · 来源策略已结束", " · Source ended")}</small>
          {own && <Link to={"/strategies?tab=versions&plan=" + encodeURIComponent(p.id)}>{automationText(t)("versions")} →</Link>}
          <Link to={"/wallet?tab=history&section=copy&leader=" + encodeURIComponent(p.leader)}>
            {own || bot ? t("策略流水", "Strategy ledger") : t("跟单流水", "View fills")} →</Link>
        </div>
      </article>;
    })}
    {current && selected && <ManagePlan plan={current} operation={selected.operation} close={() => setSelected(undefined)} />}
    {attribution && portfolio && <AttributionDialog key={attribution.id} owner={portfolio.user.id} plan={attribution}
      close={() => setInspected(undefined)} />}
  </div>;
}
