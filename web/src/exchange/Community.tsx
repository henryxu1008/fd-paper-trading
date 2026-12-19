import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { CopyPlans, CopySetup } from "./CopyPlans";
import { useExchange } from "./data";
import { pairName, utc } from "./format";
import { useT } from "./language";
import { strategySummary } from "./strategyLabels";
import { AssetIcon, Loading } from "./ui";
import type { CopyPlan, Template } from "./types";

interface Listing {
  id: string;
  alias: string;
  symbol: string;
  template: Template;
  params: Record<string, number>;
  started_at: number;
  followers: number;
  holding: boolean;
  mine: boolean;
}

export function Community({ owner, plans }: { owner: string; plans: CopyPlan[] }) {
  const t = useT();
  const { snapshot } = useExchange();
  const [selected, setSelected] = useState<Listing>();
  const [search, setSearch] = useState("");
  const board = useQuery({
    queryKey: ["exchange", "portfolio", "traders", owner],
    queryFn: async ({ signal }) => (await api.get<{ items: Listing[] }>("/exchange/traders", {
      signal, timeout: 10000,
    })).data,
    refetchInterval: 15000,
  });
  const term = search.trim().toLowerCase().replace("/", "");
  const list = board.data?.items.filter(row => (row.alias + " " + row.symbol).toLowerCase().includes(term));
  return <>
    <div className="trader-intro">
      <p>{t("跟随本机用户公开的自动策略。只同步策略信号，手动订单不参与。每个计划独立分配模拟资金。",
        "Copy the signals of local users’ published strategies. Manual trades are excluded. Each plan has a separate practice budget.")}</p>
      <Link to="/strategies?tab=mine" className="outline">{t("交易员入驻", "Become a trader")}<IconArrowUpRight size={15} /></Link>
    </div>
    {!!plans.length && <CopyPlans plans={plans} />}
    <div className="trader-tools">
      <input type="search" aria-label={t("搜索别名或交易对", "Find an alias or pair")}
        placeholder={t("搜索别名或交易对", "Find an alias or pair")} value={search} onChange={e => setSearch(e.target.value)} />
      <button className="outline" onClick={() => void board.refetch()} disabled={board.isFetching}>
        <IconRefresh size={16} />{t("刷新", "Refresh")}
      </button>
    </div>
    {board.isError && <p role="alert" className="down">{t("更新失败，请重试。", "Could not update. Please retry.")}</p>}
    {!list && !board.isError && <Loading />}
    {list && !list.length && <div className="empty panel">
      <p>{term ? t("没有匹配的交易员。", "No matching traders.")
        : t("暂无公开策略。先启动私人策略，再从「我的策略」申请入驻。", "No strategies are public. Start one and publish it from My strategies.")}</p>
      {!term && <Link className="primary" to="/strategies">{t("策略中心", "Strategies")}</Link>}
    </div>}
    <div className="demo-grid community-grid">
      {list?.map(row => {
        const market = snapshot?.markets.find(m => m.symbol === row.symbol);
        const active = plans.some(plan => plan.publication_id === row.id);
        return <article className="panel" key={row.id}>
          <div className="demo-top">
            {market && <AssetIcon market={market} size={38} />}
            <div><h2>{row.alias}</h2><p>{strategySummary(row.template, row.params, t)}</p></div>
            <Link to={"/trade/" + row.symbol}>{market ? pairName(market) : row.symbol}<IconArrowUpRight size={15} /></Link>
          </div>
          <dl>
            <div><dt>{t("跟单人数", "Followers")}</dt><dd>{row.followers}</dd></div>
            <div><dt>{t("当前状态", "Status")}</dt><dd>{row.holding ? t("持仓中", "Holding") : t("空仓", "Flat")}</dd></div>
            <div><dt>{t("开始时间", "Started")} · UTC</dt><dd>{utc(row.started_at, true).slice(0, 16)}</dd></div>
          </dl>
          {row.mine ? <Link className="outline" to="/strategies?tab=mine">{t("管理我的策略", "Manage my strategy")}</Link>
            : <button className="primary" disabled={active || !market?.open || board.isError} onClick={() => setSelected(row)}>
              {active ? t("已启用", "Enabled") : t("自动跟单", "Auto copy")}</button>}
        </article>;
      })}
    </div>
    {selected && <CopySetup origin="trader" id={selected.id} alias={selected.alias} symbol={selected.symbol}
      holding={selected.holding} close={() => setSelected(undefined)} />}
  </>;
}
