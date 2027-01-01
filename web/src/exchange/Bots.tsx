import { useSiteText } from "./TrialProvider";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { IconArrowUpRight, IconPlayerPlay } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { BotLadder } from "./BotLadder";
import { CopyPlans } from "./CopyPlans";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { validAmount } from "./estimate";
import { amount, pairName, utc } from "./format";
import { localError, useT } from "./language";
import { AssetIcon, Loading } from "./ui";
import { Protected } from "./Wallet";
import type { BotRequest, BotSettings, CopyPlan, Market, Portfolio } from "./types";
import "./leaders.css";
import "./strategies.css";
import "./bots.css";

type Bot = BotSettings["bot"];
type Preview = Pick<CopyPlan, "next_at" | "grid">;

function Builder({ wallet, kind, markets, started }: {
  wallet: Portfolio; kind: Bot; markets: Market[]; started: () => void;
}) {
  const site = useSiteText();
  const t = useT();
  const { snapshot, busy, run, stale, unavailable, checking, actionError } = useExchange();
  const [symbol, setSymbol] = useState(markets[0].symbol);
  const market = markets.find(row => row.symbol === symbol);
  const [budget, setBudget] = useState("500");
  const [fixed, setFixed] = useState("50");
  const [count, setCount] = useState(6);
  const [interval, setIntervalBars] = useState(6);
  const [low, setLow] = useState("");
  const [high, setHigh] = useState("");
  const [stop, setStop] = useState("");
  const [take, setTake] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [failed, setFailed] = useState(false);
  const grid = kind === "grid";
  // Freeze the initial range, so a tick cannot silently change a user's draft.
  const ready = market?.open && Number(market.ask) > 0;
  const seeded = useRef(false);
  useEffect(() => {
    if (!grid || !ready || !market || seeded.current) return;
    seeded.current = true;
    setLow(previous => previous || new Decimal(market.ask).times("0.95").toFixed(market.precision));
    setHigh(previous => previous || new Decimal(market.ask).times("1.05").toFixed(market.precision));
  }, [grid, ready, market]);
  const available = wallet.risk?.spendable ?? wallet.available;
  const cap = validAmount(fixed) ? new Decimal(fixed).times(grid ? count : 1) : null;
  const error = !validAmount(budget) || new Decimal(budget).lt(10) || new Decimal(budget).gt(available)
      || !cap || new Decimal(fixed).lt(1) || cap.gt(budget)
    ? t("预算至少 10 且不超过可用额，每笔至少 1，全部网格买入上限之和不能超过预算。",
        "Budget must be 10 or more within available cash. Allow at least 1 per order and cover all grid buys.")
    : (stop && (!validAmount(stop) || Number(stop) >= 100)) || (take && !validAmount(take))
    ? t("止盈和止损须为正数，止损须小于 100%。", "Use positive percentages and keep the loss cut below 100%.")
    : !ready || stale || !market || !snapshot
    ? t("等待有效报价", "Waiting for a quote")
    : grid && (!validAmount(low, market.precision) || !validAmount(high, market.precision)
      || new Decimal(low).gte(market.ask) || new Decimal(high).lte(market.ask))
    ? t("请让价格区间包含当前卖一价，并检查价格精度。", "Place the best ask inside the range and check tick precision.")
    : "";
  const draft: BotRequest = {
    symbol, budget, fixed, stop_pct: stop || undefined, take_pct: take || undefined,
    ...(grid ? { bot: "grid", lower: low, upper: high, count } : { bot: "dca", interval_bars: interval }),
  };
  const key = error ? "" : JSON.stringify(draft);
  const [settled, setSettled] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(key), 350);
    return () => window.clearTimeout(timer);
  }, [key]);
  const preview = useQuery({
    queryKey: ["exchange", "bot-preview", wallet.user.id, key, Math.floor((snapshot?.time ?? 0) / 14400)],
    queryFn: async ({ signal }) => (await api.post<Preview>("/exchange/bots/preview", draft, { signal })).data,
    enabled: !!key && key === settled, retry: false, refetchOnWindowFocus: false, gcTime: 0,
  });
  const blocked = !!error || settled !== key || !preview.data || preview.isFetching || preview.isError || busy || unavailable;
  const title = grid ? t("现货网格", "Spot grid") : t("定额定投", "Recurring buy");
  const problem = error || (preview.isError
    ? grid && (preview.error as { response?: { status?: number } }).response?.status === 400
      ? t("请扩大网格间距以覆盖双边手续费，或提高每笔上限。",
          "Widen the grid to cover both fees or raise the buy limit.")
      : localError(preview.error, t) : "");
  async function start(e: FormEvent) {
    e.preventDefault();
    if (!snapshot || blocked) return;
    const outcome = await run({ action: "bot_start", ...draft, quoted_at: snapshot.time });
    if (outcome === "confirmed") started();
    else if (outcome === "pending") setConfirm(false);
    else setFailed(true);
  }
  const input = (label: string, value: string, set: (next: string) => void, unit = "USDT") =>
    <label><span>{label} · {unit}</span>
      <input value={value} inputMode="decimal" maxLength={16} placeholder={unit === "%" ? t("选填", "Optional") : undefined}
        onChange={e => set(e.target.value.trim())} />
    </label>;
  return <div className="strategy-layout">
    <form className="panel strategy-form" onSubmit={e => {
      e.preventDefault();
      if (!blocked) { setFailed(false); setConfirm(true); }
    }}>
      <div className="strategy-market"><h2>{title}</h2>
        <span>{t("交易可用", "Trading available")} {amount(available)} USDT</span></div>
      <label>{t("交易对", "Pair")}
        <select value={symbol} onChange={e => {
          seeded.current = false;
          setSymbol(e.target.value);
          setLow("");
          setHigh("");
        }}>
          {markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
        </select>
      </label>
      <div className="strategy-parameters">
        {input(t("策略预算", "Strategy budget"), budget, setBudget)}
        {input(t("每笔上限", "Per buy"), fixed, setFixed)}
        {grid && <>
          {input(t("价格下限", "Lower price"), low, setLow)}
          {input(t("价格上限", "Upper price"), high, setHigh)}
        </>}
      </div>
      {grid ? <label>{t("网格数量", "Grid count")}
        <select value={count} onChange={e => setCount(Number(e.target.value))}>
          {Array.from({ length: 19 }, (_, i) => <option key={i + 2}>{i + 2}</option>)}
        </select>
      </label> : <label>{t("买入间隔", "Buy interval")}
        <select value={interval} onChange={e => setIntervalBars(Number(e.target.value))}>
          {[1, 2, 3, 6, 12, 42].map(n => <option key={n} value={n}>{n * 4}h</option>)}
        </select>
      </label>}
      <div className="strategy-parameters">
        {input(t("止损", "Loss cut"), stop, setStop, "%")}
        {input(t("止盈", "Profit"), take, setTake, "%")}
      </div>
      {problem && <p role="alert" className="down">{problem}</p>}
      {preview.isError && !error && <button type="button" className="outline" onClick={() => void preview.refetch()}>
        {t("重试", "Retry")}
      </button>}
      <button className="primary" disabled={blocked}><IconPlayerPlay size={17} />{t("启动机器人", "Start bot")}</button>
    </form>
    <section className="panel strategy-result">
      <div className="strategy-market">
        {market && <><AssetIcon market={market} size={29} /><h2>{pairName(market)}</h2></>}
        <div>{t("卖一价", "Best ask")} <strong>{ready ? amount(market.ask) : "—"}</strong></div>
      </div>
      {grid ? <>
        <div className="form-row"><h2>{t("网格预览", "Grid preview")}</h2>
          <b>{amount(cap?.toFixed())} USDT</b></div>
        <p>{t("从空仓开始。卖一价先高于买入线再回落时买入，买一价到达上一档时卖出该格持仓。每格独立循环。",
          "Start flat. Buy on a dip after the ask has been above a buy level. Sell that lot when the bid reaches the next level up. Each grid cycles independently.")}</p>
        {preview.data?.grid && market && <BotLadder rows={preview.data.grid.map(row => ({
          ...row, armed: new Decimal(market.ask).gt(row.buy),
        }))} />}
      </> : <>
        <div className="form-row"><h2>{t("下次定投", "Next buy")}</h2>
          <b>{preview.data?.next_at ? utc(preview.data.next_at, true) + " UTC" : "—"}</b></div>
        <p>{t("按 UTC 四小时周期对齐，从下一次计划时间开始买入。剩余现金低于每笔上限时跳过该次买入。",
          "Buys start at the next scheduled 4-hour UTC boundary. A buy is skipped when cash falls below the per-buy limit.")}</p>
      </>}
      <p>{t("每笔上限含手续费，实际成交受盘口深度限制。报价过期时暂停，恢复后不按历史价补单。",
        "The buy limit includes fees. Book depth can limit fills. Stale quotes suspend trading and missed orders are never filled at past prices.")}</p>
      <p>{t("按计划总盈亏占初始预算的比例触发退出。暂停期间仍会执行保护。", "Exit at the selected gain or loss on the plan budget. Protection continues during a pause.")}</p>
    </section>
    {confirm && <Dialog title={title + " · " + symbol} close={() => setConfirm(false)} busy={busy && !checking}>
      <form className="money-form" onSubmit={start}>
        <div className="form-row">{t("策略预算", "Strategy budget")}<b>{amount(budget)} USDT</b></div>
        <div className="form-row">{t("每笔上限", "Per buy")}<b>{amount(fixed)} USDT</b></div>
        {grid ? <div className="form-row">{t("网格数量", "Grid count")}<b>{count} · {amount(low)} – {amount(high)}</b></div>
          : <div className="form-row">{t("买入间隔", "Buy interval")}<b>{interval * 4}h</b></div>}
        {stop && <div className="form-row">{t("止损", "Loss cut")}<b>{stop}%</b></div>}
        {take && <div className="form-row">{t("止盈", "Profit")}<b>{take}%</b></div>}
        <p>{site?.("bot") ?? t("确认后划出独立预算。关闭浏览器后，本机服务仍会按策略处理订单。",
          "Confirmation sets aside a separate budget. The local service continues processing strategy orders after the browser closes.")}</p>
        {(problem || failed) && <p role="alert" className="down">{problem || actionError ||
          t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
        <button className="primary" disabled={blocked}>{t("确认启动", "Confirm start")}</button>
      </form>
    </Dialog>}
  </div>;
}

function Center({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const { snapshot, marketFailed, refresh } = useExchange();
  const [params, change] = useSearchParams();
  const tab = params.get("tab");
  const plans = wallet.copies?.filter(p => p.origin === "bot") ?? [];
  const markets = snapshot?.markets.filter(m => m.category === "crypto") ?? [];
  const kind = tab === "dca" ? "dca" : "grid";
  const mine = tab === "mine";
  return <section className="demo-leaders strategy-center bot-center">
    <header className="page-top"><h1>{t("交易机器人", "Trading bots")}</h1>
      <Link className="outline" to="/review?source=bot">{t("交易复盘", "Trade review")}<IconArrowUpRight size={16} /></Link>
    </header>
    <div className="category-tabs">
      <button aria-pressed={!mine && kind === "grid"} onClick={() => change({})}>{t("现货网格", "Spot grid")}</button>
      <button aria-pressed={tab === "dca"} onClick={() => change({ tab: "dca" })}>{t("定额定投", "Recurring buy")}</button>
      <button aria-pressed={mine} onClick={() => change({ tab: "mine" })}>{t("我的机器人", "My bots")} ({plans.length})</button>
    </div>
    {mine ? plans.length ? <CopyPlans plans={plans} /> : <div className="panel empty">
      <p>{t("还没有运行中的机器人。", "No active bots yet.")}</p>
      <button className="primary" onClick={() => change({})}>{t("现货网格", "Spot grid")}</button>
    </div> : markets.length ? <Builder key={kind} wallet={wallet} kind={kind} markets={markets}
      started={() => change({ tab: "mine" })} /> : <Loading retry={marketFailed ? refresh : undefined} />}
  </section>;
}

export default function Bots() {
  return <Protected>{wallet => <Center key={wallet.user.id} wallet={wallet} />}</Protected>;
}
