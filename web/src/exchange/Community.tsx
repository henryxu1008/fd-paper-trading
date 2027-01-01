import { useSiteText } from "./TrialProvider";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { CopyPlans, CopySetup } from "./CopyPlans";
import { AttributionDialog, Grade, ReturnEvidence, type Assessment, type Performance } from "./CommunityEvidence";
import { useExchange } from "./data";
import { fmt, pairName, signed, tone, utc } from "./format";
import { useT } from "./language";
import { evidenceText } from "./locales/evidence";
import { strategySummary } from "./strategyLabels";
import { AssetIcon, Loading } from "./ui";
import type { CopyPlan, Template } from "./types";

export interface Listing {
  id: string;
  social_author?: string | null;
  alias: string;
  symbol: string;
  template: Template;
  params: Record<string, number>;
  started_at: number;
  followers: number;
  holding: boolean;
  selling?: boolean;
  mine: boolean;
  performance?: Performance | null;
  assessment?: Assessment | null;
}

type Metric = "return" | "win" | "followers" | "fills" | "latest" | "grade" | "drawdown";
function metric(row: Listing, order: Metric) {
  const stats = row.performance;
  switch (order) {
    case "return": return stats?.realized_pct ?? null;
    case "win": return stats?.exits && stats.realized_pct != null ? 100 * stats.wins / stats.exits : null;
    case "grade": return row.assessment?.grade ? { A: 3, B: 2, C: 1 }[row.assessment.grade] : null;
    case "drawdown": return row.assessment?.drawdown_pct == null ? null : -row.assessment.drawdown_pct;
    case "followers": return row.followers;
    case "fills": return stats?.fills ?? null;
    case "latest": return row.started_at;
  }
}

export function rankTraders(rows: Listing[], order: Metric) {
  return [...rows].sort((a, b) => {
    const first = metric(a, order), second = metric(b, order);
    if (first == null || second == null) return Number(first == null) - Number(second == null);
    return second - first || b.followers - a.followers || b.started_at - a.started_at;
  });
}

export function useTraderBoard(owner: string, days: string) {
  return useQuery({
    queryKey: ["exchange", "portfolio", "traders", owner, days],
    queryFn: async ({ signal }) => (await api.get<{ items: Listing[] }>("/exchange/traders", {
      signal, timeout: 10000, params: { days },
    })).data,
    refetchInterval: 15000, gcTime: 0,
  });
}

export function Community({ owner, plans }: { owner: string; plans: CopyPlan[] }) {
  const site = useSiteText();
  const t = useT(), w = evidenceText(t);
  const { snapshot } = useExchange();
  const [selectedId, setSelected] = useState<string>();
  const [inspected, setInspected] = useState<string>();
  const [archive, setArchive] = useState(false);
  const [search, setSearch] = useState("");
  const [days, setDays] = useState("30");
  const [order, setOrder] = useState<Metric>("return");
  const board = useTraderBoard(owner, days);
  const term = search.trim().toLowerCase().replace("/", "");
  const list = board.data && !board.isError ? rankTraders(board.data.items.filter(row =>
    (row.alias + " " + row.symbol).toLowerCase().includes(term)), order) : undefined;
  const selected = list?.find(row => row.id === selectedId);
  const evidence = list?.find(row => row.id === inspected && row.assessment);
  return <>
    <div className="trader-intro">
      <p>{site?.("community") ?? t("跟随本机用户公开的自动策略。只同步策略信号，手动订单不参与。每个计划独立分配练习资金。",
        "Copy the signals of local users’ published strategies. Manual trades are excluded. Each plan has a separate practice budget.")}</p>
      <button type="button" className="outline" onClick={() => setArchive(true)}>{w("archive")}</button>
      <Link to="/strategies?tab=mine" className="outline">{t("交易员入驻", "Become a trader")}<IconArrowUpRight size={15} /></Link>
    </div>
    {!!plans.length && <CopyPlans plans={plans} />}
    <div className="trader-tools">
      <input type="search" aria-label={t("搜索别名或交易对", "Find an alias or pair")}
        placeholder={t("搜索别名或交易对", "Find an alias or pair")} value={search} onChange={e => setSearch(e.target.value)} />
      <select aria-label={t("统计窗口", "Performance window")} value={days} onChange={e => setDays(e.target.value)}>
        {["7", "30", "90"].map(n => <option value={n} key={n}>{n} {t("天", "days")}</option>)}
      </select>
      <select aria-label={t("排行依据", "Rank by")} value={order} onChange={e => setOrder(e.target.value as Metric)}>
        <option value="return">{t("已实现回报率", "Realized return")}</option>
        <option value="grade">{w("rating")}</option>
        <option value="drawdown">{w("drawdown")} ↑</option>
        <option value="win">{t("胜率", "Win rate")}</option>
        <option value="followers">{t("跟单人数", "Followers")}</option>
        <option value="fills">{t("成交次数", "Fills")}</option>
        <option value="latest">{t("最新发布", "Newest")}</option>
      </select>
      <button className="outline" onClick={() => void board.refetch()} disabled={board.isFetching}>
        <IconRefresh size={16} />{t("刷新", "Refresh")}
      </button>
    </div>
    <p className="rank-note">{t("仅统计本次公开期间的成交记录。已实现回报率为卖出净损益除以对应成本，胜率按卖出笔数计算。无样本或未公开的指标排在末尾。",
      "Only simulated fills during this listing count. Return is net realized P&L divided by sold cost basis. Win rate counts sales. Missing metrics rank last.")}</p>
    {board.isError && <p role="alert" className="down">{t("更新失败，请重试。", "Could not update. Please retry.")}</p>}
    {!list && !board.isError && <Loading />}
    {list && !list.length && <div className="empty panel">
      <p>{term ? t("没有匹配的交易员。", "No matching traders.")
        : t("暂无公开策略。先启动私人策略，再从「我的策略」申请入驻。", "No strategies are public. Start one and publish it from My strategies.")}</p>
      {!term && <Link className="primary" to="/strategies">{t("策略中心", "Strategies")}</Link>}
    </div>}
    <div className="demo-grid community-grid">
      {list?.map((row, index) => {
        const market = snapshot?.markets.find(m => m.symbol === row.symbol);
        const active = plans.some(plan => plan.publication_id === row.id);
        const result = metric(row, "return"), wins = metric(row, "win");
        return <article className="panel" key={row.id}>
          <div className="demo-top">
            <b className="trader-rank">{metric(row, order) != null ? "#" + (index + 1) : "—"}</b>
            {market && <AssetIcon market={market} size={38} />}
            <div><h2>{row.social_author
              ? <Link to={"/social?trader=" + encodeURIComponent(row.social_author)} style={{ fontSize: "inherit" }}>
                {row.alias}<IconArrowUpRight size={15} /></Link>
              : row.alias}</h2><p>{strategySummary(row.template, row.params, t)}</p></div>
            <Link to={"/trade/" + row.symbol}>{market ? pairName(market) : row.symbol}<IconArrowUpRight size={15} /></Link>
          </div>
          {row.performance ? <dl className="public-metrics">
            <div><dt>{t("已实现回报率", "Realized return")}</dt><dd className={tone(result ?? 0)}>
              {result == null ? "—" : signed(result) + "%"}</dd></div>
            <div><dt>{t("胜率", "Win rate")}</dt><dd>{wins == null ? "—" : fmt(wins, 1) + "%"}</dd></div>
            <div><dt>{t("成交 / 卖出", "Fills / sells")}</dt><dd>{row.performance.fills} / {row.performance.exits}</dd></div>
            {row.assessment && <Grade assessment={row.assessment} />}
          </dl> : <p className="rank-note">{t("未公开绩效", "Performance not shared")}</p>}
          <dl>
            <div><dt>{t("跟单人数", "Followers")}</dt><dd>{row.followers}</dd></div>
            <div><dt>{t("当前状态", "Status")}</dt><dd>
              {row.selling ? t("卖出中", "Selling") : row.holding ? t("持仓中", "Holding") : t("空仓", "Flat")}
            </dd></div>
            <div><dt>{t("开始时间", "Started")} · UTC</dt><dd>{utc(row.started_at, true).slice(0, 16)}</dd></div>
          </dl>
          {row.assessment && <button type="button" className="outline trader-evidence" onClick={() => setInspected(row.id)}>
            {w("verify")}
          </button>}
          {row.mine ? <Link className="outline" to="/strategies?tab=mine">{t("管理我的策略", "Manage my strategy")}</Link>
            : <button className="primary" disabled={active || !market?.open} onClick={() => setSelected(row.id)}>
              {active ? t("已启用", "Enabled") : t("自动跟单", "Auto copy")}</button>}
        </article>;
      })}
    </div>
    {selected && <CopySetup origin="trader" id={selected.id} alias={selected.alias} symbol={selected.symbol}
      holding={selected.holding} close={() => setSelected(undefined)} />}
    {evidence && <ReturnEvidence owner={owner} row={evidence} days={days} close={() => setInspected(undefined)} />}
    {archive && <AttributionDialog key={owner} owner={owner} close={() => setArchive(false)} />}
  </>;
}
