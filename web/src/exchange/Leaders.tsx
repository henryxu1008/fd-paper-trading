import { FillChannels } from "./FillChannels";
import { fillText } from "./locales/fillChannels";
import { fundedCopies } from "./CopyPerformance";
import { useSiteText } from "./TrialProvider";
import { strategyFeed } from "./historyData";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { CopyPlans, CopySetup, displayName } from "./CopyPlans";
import { EquityCurve } from "./EquityCurve";
import { IconArrowUpRight, IconCheck, IconUserPlus } from "@tabler/icons-react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { amount, fmt, pairName, signed, tone, utc } from "./format";
import { useT } from "./language";
import { Community } from "./Community";
import { strategySummary } from "./strategyLabels";
import type { Template } from "./types";
import { AssetIcon, Loading } from "./ui";
import "./leaders.css";

interface Example {
  id: string;
  symbol: string;
  template: Template;
  params: Record<string, number>;
  equity: number[];
  position: string;
  return_pct: number;
  drawdown_pct: number;
  trades: number;
}
interface Ranking {
  start: number;
  end: number;
  interval: number;
  initial: string;
  fee: string;
  leaders: Example[];
  source?: string;
  waiting?: string[];
}

export default function Leaders() {
  const site = useSiteText();
  const t = useT();
  const { signedIn, portfolio, snapshot, walletFailed, refresh } = useExchange();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const mine = params.get("tab") === "mine";
  const channel = params.get("tab") === "fills";
  const traders = params.get("tab") === "traders";
  const watching = params.get("tab") === "watching";
  const owner = portfolio?.user.id;
  const plans = fundedCopies(portfolio?.copies);
  const [setup, setSetup] = useState<Example>();
  const board = useQuery<Ranking>({
    queryKey: ["exchange", "leaders"], enabled: !traders && !mine && !channel, staleTime: 60_000, refetchInterval: query => query.state.data?.waiting?.length ? 5000 : 60_000,
    queryFn: async ({ signal }) => (await api.get<Ranking>("/exchange/leaders", { signal, timeout: 10000 })).data,
  });
  const key = ["exchange", "portfolio", "following", owner];
  const follows = useQuery({
    queryKey: key, enabled: !!owner,
    queryFn: async ({ signal }) => (await api.get<string[]>("/exchange/following", { signal, timeout: 10000 })).data,
  });
  const change = useSessionMutation({
    mutationFn: async ({ id, enabled }: { id: string; enabled: boolean }) =>
      api.put("/exchange/following/" + id, { enabled }, { timeout: 10000 }),
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  });
  if ((mine || traders || watching || channel) && !signedIn) return <Navigate replace to="/login"
    state={{ from: "/copy-trading?tab=" + params.get("tab") }} />;
  const data = board.data;
  const tracked = follows.data ?? [];
  const running = plans.filter(p => p.status === "RUNNING").length;
  const tabs = <div className="category-tabs">
    <button aria-pressed={!mine && !traders && !watching && !channel} onClick={() => setParams({})}>{t("交易员排行", "Leaderboard")}</button>
    <button aria-pressed={traders} onClick={() => setParams({ tab: "traders" })}>{t("社区交易员", "Community traders")}</button>
    <button aria-pressed={channel} onClick={() => setParams({ tab: "fills" })}>{fillText(t)("title")}</button>
    <button aria-pressed={watching} onClick={() => setParams({ tab: "watching" })}>{t("我的关注", "Watchlist")}
      {owner && follows.data && " (" + tracked.length + ")"}</button>
    <button aria-pressed={mine} onClick={() => setParams({ tab: "mine" })}>{t("我的跟单", "Following")}
      {owner && " (" + plans.length + ")"}</button>
  </div>;
  if (channel) return <section className="demo-leaders">
    <h1>{fillText(t)("title")}</h1>
    {tabs}
    {owner ? <FillChannels key={owner} owner={owner} plans={plans} /> : <Loading retry={walletFailed ? refresh : undefined} />}
  </section>;
  if (mine) return <section className="demo-leaders">
    <h1>{t("我的跟单", "Following")}</h1>
    {tabs}
    {!owner ? <Loading retry={walletFailed ? refresh : undefined} /> : plans.length ? <>
      <p className="copy-counts">{t("运行中", "Running")} {running} · {t("已暂停", "Paused")} {plans.filter(p => p.status === "PAUSED").length}
        {" · "}{t("卖出或结算中", "Selling or exiting")} {plans.filter(p => p.status === "SELLING" || p.status === "EXITING").length}</p>
      <CopyPlans key={owner} plans={plans} />
    </> : <div className="empty">
      <p>{t("还没有使用账户额度的跟单计划。关注交易员只会加入收藏。", "No funded copy plans. Watching a trader only adds a bookmark.")}</p>
      <button className="primary" onClick={() => setParams({})}>{t("查看排行", "View leaderboard")}</button>
    </div>}
    <Link className="gold" to="/wallet?tab=history&section=copy">{t("跟单流水", "View fills")} →</Link>
  </section>;
  if (traders) return <section className="demo-leaders">
    <h1>{t("社区交易员", "Community traders")}</h1>
    {tabs}
    {owner ? <Community key={owner} owner={owner} plans={plans.filter(p => p.origin === "trader")} />
      : <Loading retry={walletFailed ? refresh : undefined} />}
  </section>;
  if (!data || (signedIn && (!owner || !follows.data))) {
    const retry = board.isError || follows.isError || walletFailed;
    return <section className="demo-leaders">{tabs}{!watching && plans.length > 0 && <CopyPlans plans={plans} />}<Loading retry={retry ? () => {
      if (owner) void follows.refetch();
      void board.refetch();
      refresh();
    } : undefined} /></section>;
  }
  const list = data.leaders.filter(row => !watching || tracked.includes(row.id));
  return <section className="demo-leaders">
    <h1>{t("跟单交易", "Copy trading")}</h1>
    <p>{site?.("traders") ?? t("关注仅收藏交易员。启用自动跟单后，独立预算将跟随示例的现货成交信号。关闭浏览器后，本机服务仍会执行。",
      "Watch a trader or enable automatic spot copying with a separate budget. Copying continues while the local service runs.")}</p>
    {tabs}
    {(change.isError || follows.isError || board.isError) && <p role="alert" className="down">
      {t("更新失败，请重试。", "Could not update. Please retry.")}</p>}
    {!watching && plans.length > 0 && <CopyPlans plans={plans} />}
    {!!data.waiting?.length && <p role="status">{t("等待完整的收盘行情，暂不排行或开新计划", "Waiting for completed bars")} · {data.waiting.map(displayName).join(", ")}</p>}
    {setup && <CopySetup origin="copy" leader={setup.id} symbol={setup.symbol} position={setup.position} close={() => setSetup(undefined)} />}
    {watching && !tracked.length && <div className="empty">
      <p>{t("你还没有关注演示交易员。", "You are not following any Copy trading.")}</p>
      <button className="primary" onClick={() => setParams({})}>{t("查看排行", "View leaderboard")}</button>
    </div>}
    <div className="demo-grid">{list.map(row => {
      const market = snapshot?.markets.find(m => m.symbol === row.symbol);
      const active = tracked.includes(row.id);
      const name = displayName(row.id);
      const copying = plans.some(p => p.leader === row.id);
      return <article key={row.id} className="panel">
        <div className="demo-top">
          {market && <AssetIcon market={market} size={40} />}
          <div><h2>{name} <small>#{data.leaders.indexOf(row) + 1}</small></h2>
            <p>{strategySummary(row.template, row.params, t)}</p></div>
          <Link to={"/trade/" + row.symbol}>{market ? pairName(market) : row.symbol}<IconArrowUpRight size={15} /></Link>
        </div>
        <div className="demo-performance">
          <div><small>{t("21 日回测收益率", "21-day backtest")}</small>
            <strong className={tone(row.return_pct)}>{signed(row.return_pct)}%</strong></div>
          <EquityCurve values={row.equity} start={data.start} interval={data.interval} />
        </div>
        <dl>
          <div><dt>{t("最大回撤", "Max drawdown")}</dt><dd>{fmt(row.drawdown_pct)}%</dd></div>
          <div><dt>{t("成交笔数", "Trades")}</dt><dd>{row.trades}</dd></div>
          <div><dt>{t("每次买入", "Buy size")}</dt><dd>{amount(row.params.quantity)} {market?.base}</dd></div>
        </dl>
        <p className="leader-pos">{Number(row.position) > 0 ? t("示例持仓 ", "Leader holds ") + amount(row.position) + " " + market?.base : t("示例空仓", "Leader is flat")}</p>
        <details className="copy-performance">
          <summary>{t("交易员详情", "Trader details")}</summary>
          <p>{t("策略回测", "Strategy backtest")} · {strategyFeed(data.source, t)}</p>
          <p>{utc(data.start, true)} — {utc(data.end, true)} UTC</p>
          <p>{t("初始资金", "Starting capital")} {amount(data.initial)} USDT · {t("手续费", "Fee")} {amount(Number(data.fee) * 100)}%</p>
          <p>{t("下次信号检查", "Next signal check")} · {utc(data.end + data.interval, true)} UTC</p>
        </details>
        {owner ? <div className="copy-buttons"><button className="outline" aria-pressed={active}
          disabled={change.isPending || follows.isFetching}
          onClick={() => change.mutate({ id: row.id, enabled: !active })}>
          {active ? <IconCheck size={17} /> : <IconUserPlus size={17} />}
          {active ? t("取消关注", "Unfollow") : t("关注", "Watch")} {name}
        </button>
        <button className="primary" aria-label={t("自动跟单 ", "Copy ") + name} disabled={copying || !market?.open}
          onClick={() => setSetup(row)}>{copying ? t("已启用", "Enabled") : t("自动跟单", "Auto copy")}</button>
        </div> : <Link className="primary" to="/login" state={{ from: "/copy-trading" }}>
          {t("登录后跟单", "Log in to follow")}</Link>}
      </article>;
    })}</div>
    <p className="demo-method">{strategyFeed(data.source, t)} · {t("回测区间", "Backtest window")} · {utc(data.start, true)} — {utc(data.end, true)} UTC</p>
    <p>{t("使用已收盘的 4 小时 K 线，以 {initial} USDT 起步。按收盘价成交，单边手续费 {fee}%，不计滑点。实际跟单按盘口逐档撮合，可能产生滑点。历史结果不能预测未来。",
      "Each template starts with {initial} USDT and trades at completed 4-hour closes. A {fee}% fee applies per fill with no slippage. Copy fills can incur slippage. Past outcomes cannot predict future returns.")
      .replace("{initial}", amount(data.initial)).replace("{fee}", amount(Number(data.fee) * 100))}</p>
  </section>;
}
