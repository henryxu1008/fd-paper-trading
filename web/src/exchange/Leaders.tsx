import { useLayoutEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { IconArrowUpRight, IconCheck, IconUserPlus } from "@tabler/icons-react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { amount, fmt, pairName, signed, tone, utc } from "./format";
import { useT, type Translate } from "./language";
import { AssetIcon, Loading } from "./ui";
import "./leaders.css";

interface Example {
  id: string;
  symbol: string;
  template: "sma_cross" | "rsi_reversion" | "macd_cross" | "bollinger_breakout" | "dca";
  params: Record<string, number>;
  equity: number[];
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
}

function strategy({ template, params: p }: Example, t: Translate) {
  switch (template) {
    case "sma_cross": return t("均线交叉", "SMA cross") + " · " + p.fast + "/" + p.slow;
    case "macd_cross": return t("MACD 交叉", "MACD cross") + " · " + [p.fast, p.slow, p.signal].join("/");
    case "rsi_reversion": return t("RSI 回归", "RSI reversion") + " · " + [p.period, p.oversold, p.overbought].join("/");
    case "bollinger_breakout": return t("布林带突破", "Bollinger breakout") + " · " + p.period + "/" + p.std_mult;
    case "dca": return t("定期买入", "DCA") + " · " + p.interval_bars * 4 + "h";
  }
}

function Curve({ example, start, interval }: { example: Example; start: number; interval: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const { equity, return_pct: change } = example;
  const t = useT();
  useLayoutEffect(() => {
    if (!ref.current) return;
    const node = ref.current;
    const chart = createChart(node, {
      width: node.clientWidth, height: node.clientHeight, autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { visible: false } },
      rightPriceScale: { visible: false, scaleMargins: { top: 0.09, bottom: 0.08 } },
      timeScale: { visible: false, fixLeftEdge: true, fixRightEdge: true },
      crosshair: { horzLine: { visible: false }, vertLine: { visible: false } },
      handleScroll: false, handleScale: false,
    });
    const color = change >= 0 ? "#0ecb81" : "#ff6073";
    const area = chart.addAreaSeries({
      lineColor: color, lineWidth: 2, topColor: color + "42", bottomColor: color + "04",
      priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
    });
    area.setData(equity.map((value, i) => ({ time: (start + i * interval) as UTCTimestamp, value })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [equity, start, interval, change]);
  return <div className="demo-curve" ref={ref} role="img" aria-label={
    t("模拟权益曲线", "Practice equity") + " " + fmt(equity[0]) + " → " + fmt(equity[equity.length - 1]) + " USDT"
  } />;
}

export default function Leaders() {
  const t = useT();
  const { signedIn, portfolio, snapshot, walletFailed, refresh } = useExchange();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const mine = params.get("tab") === "mine";
  const owner = portfolio?.user.id;
  const board = useQuery({
    queryKey: ["exchange", "leaders"], staleTime: 60_000, refetchInterval: 300_000,
    queryFn: async ({ signal }) => (await api.get<Ranking>("/exchange/leaders", { signal, timeout: 10000 })).data,
  });
  const key = ["exchange", "portfolio", "following", owner];
  const follows = useQuery({
    queryKey: key, enabled: !!owner,
    queryFn: async ({ signal }) => (await api.get<string[]>("/exchange/following", { signal, timeout: 10000 })).data,
  });
  const change = useMutation({
    mutationFn: async ({ id, enabled }: { id: string; enabled: boolean }) =>
      api.put("/exchange/following/" + id, { enabled }, { timeout: 10000 }),
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  });
  if (mine && !signedIn) return <Navigate replace to="/login" state={{ from: "/copy-trading?tab=mine" }} />;
  const data = board.data;
  const tracked = follows.data ?? [];
  if (!data || (signedIn && (!owner || !follows.data))) {
    const retry = board.isError || follows.isError || walletFailed;
    return <Loading retry={retry ? () => {
      if (owner) void follows.refetch();
      void board.refetch();
      refresh();
    } : undefined} />;
  }
  const list = data.leaders.filter(row => !mine || tracked.includes(row.id));
  return <section className="demo-leaders">
    <h1>{t("模拟跟单", "Demo traders")}</h1>
    <p>{t("按近三周模拟收益率排序。跟单仅关注演示交易员的表现，不会自动下单或占用练习金。",
      "Ranked by simulated three-week return. Following tracks a demo trader without placing orders or using your balance.")}</p>
    <div className="category-tabs">
      <button aria-pressed={!mine} onClick={() => setParams({})}>{t("交易员排行", "Leaderboard")}</button>
      <button aria-pressed={mine} onClick={() => setParams({ tab: "mine" })}>{t("我的跟单", "Following")}
        {owner && " (" + tracked.length + ")"}</button>
    </div>
    {(change.isError || follows.isError || board.isError) && <p role="alert" className="down">
      {t("更新失败，请重试。", "Could not update. Please retry.")}</p>}
    {!list.length && <div className="empty">
      <p>{t("你还没有关注演示交易员。", "You are not following any demo traders.")}</p>
      <button className="primary" onClick={() => setParams({})}>{t("查看排行", "View leaderboard")}</button>
    </div>}
    <div className="demo-grid">{list.map(row => {
      const market = snapshot?.markets.find(m => m.symbol === row.symbol);
      const active = tracked.includes(row.id);
      const name = row.id.charAt(0).toUpperCase() + row.id.slice(1);
      return <article key={row.id} className="panel">
        <div className="demo-top">
          {market && <AssetIcon market={market} size={40} />}
          <div><h2>{name} <small>#{data.leaders.indexOf(row) + 1}</small></h2>
            <p>{strategy(row, t)}</p></div>
          <Link to={"/trade/" + row.symbol}>{market ? pairName(market) : row.symbol}<IconArrowUpRight size={15} /></Link>
        </div>
        <div className="demo-performance">
          <div><small>{t("21 日收益率", "21-day return")}</small>
            <strong className={tone(row.return_pct)}>{signed(row.return_pct)}%</strong></div>
          <Curve example={row} start={data.start} interval={data.interval} />
        </div>
        <dl>
          <div><dt>{t("最大回撤", "Max drawdown")}</dt><dd>{fmt(row.drawdown_pct)}%</dd></div>
          <div><dt>{t("成交笔数", "Trades")}</dt><dd>{row.trades}</dd></div>
          <div><dt>{t("每次买入", "Buy size")}</dt><dd>{amount(row.params.quantity)} {market?.base}</dd></div>
        </dl>
        {owner ? <button className={active ? "outline" : "primary"} aria-pressed={active}
          disabled={change.isPending || follows.isFetching}
          onClick={() => change.mutate({ id: row.id, enabled: !active })}>
          {active ? <IconCheck size={17} /> : <IconUserPlus size={17} />}
          {active ? t("取消跟单", "Unfollow") : t("跟单", "Follow")} {name}
        </button> : <Link className="primary" to="/login" state={{ from: "/copy-trading" }}>
          {t("登录后跟单", "Log in to follow")}</Link>}
      </article>;
    })}</div>
    <p className="demo-method">{t("回测区间", "Backtest window")} · {utc(data.start, true)} — {utc(data.end, true)} UTC</p>
    <p>{t(`使用已收盘的 4 小时模拟 K 线，以 ${amount(data.initial)} USDT 起步。按收盘价成交，单边手续费 ${amount(Number(data.fee) * 100)}%，不计滑点。图表展示模拟权益，历史结果不能预测未来。`,
      `Each template starts with ${amount(data.initial)} USDT and trades at completed 4-hour synthetic closes. A ${amount(Number(data.fee) * 100)}% fee applies per fill with no slippage. Charts show simulated equity. Past outcomes cannot predict future returns.`)}</p>
  </section>;
}
