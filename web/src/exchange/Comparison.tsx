import { useQuery } from "@tanstack/react-query";
import { IconArrowsExchange } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useExchange } from "./data";
import { pairName, routeFor } from "./format";
import { useT } from "./language";
import { latestMarket, matchesMarket, useQuoteClock } from "./marketSnapshot";
import { Change, Loading, Quote } from "./ui";
import { QuoteFeed } from "./QuoteFeed";
import TradingChart from "./TradingChart";
import type { ChartGroup } from "./ChartPane";
import type { Detail, Market, Product, Snapshot } from "./types";
import type { Layout } from "./workspaceStore";
import "./comparison.css";

type Board = Pick<Layout, "count" | "peers"> & { patch: (changes: Partial<Layout>) => void };

// Reserve explicitly chosen symbols first. Filling an empty slot should never
// move a later chart that is still available.
export function comparisonMarkets(available: Market[], desk: Board) {
  const slots = available.slice(0, desk.count - 1).map((_, i) => available.find(m => m.symbol === desk.peers[i]));
  const free = available.filter(m => !slots.includes(m));
  return slots.map(m => {
    if (m) return m;
    const index = free.findIndex(next => next.category === "crypto");
    return free.splice(Math.max(0, index), 1)[0];
  });
}

function Peer({ market, product, timeframe, group, select, promote }: {
  market: Market; product: Product; timeframe: Detail["timeframe"]; group: ChartGroup;
  select: React.ReactNode; promote: () => void;
}) {
  const t = useT();
  const { snapshot, stale, busy, checking, awaiting, bookVersion } = useExchange();
  const symbol = market.symbol;
  const source = snapshot?.source;
  const queryKey = ["exchange", "markets", "comparison", source, symbol, timeframe, product, bookVersion];
  const syncing = awaiting(queryKey);
  const query = useQuery({
    // Share the "markets" invalidation prefix for resume, never the order
    // ticket's cache. A slow comparison poll cannot seed an executable quote.
    queryKey, notifyOnChangeProps: syncing ? "all" : undefined,
    structuralSharing: latestMarket, refetchInterval: 3000, gcTime: 0, retry: false,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Snapshot>("/exchange/markets", { signal, params: { symbol, timeframe }, timeout: 9000 });
      if (data.source !== source || !matchesMarket(data, symbol, timeframe)) throw new Error("Unexpected chart response");
      return data;
    },
  });
  const failed = query.isError || query.isPaused;
  const frame = useQuoteClock(!failed && !stale && !syncing && query.isFetchedAfterMount ? query.data : undefined);
  const detail = frame?.detail;
  const quote = frame?.markets.find(m => m.symbol === symbol);
  const unavailable = quote && (!quote.observed_at || quote.quality === "stale" || quote.quality === "waiting" ||
    quote.quality === "unavailable" || quote.source === "unavailable" || quote.source === "waiting");
  const ready = !!quote && !unavailable && !!detail?.candles.length;
  return <section className="compare-chart">
    <header>
      {select}
      {source === "trial_quotes" && quote && <QuoteFeed market={quote} stale={stale} compact />}
      {ready && <>
        <Quote market={quote}/><Change market={quote}/>
        {!busy && !checking && <Link className="promote-chart"
          aria-label={t("打开交易对", "Open market") + " " + symbol + " · " + t("设为主图", "Make primary")}
          title={t("切换主图并清空下单草稿", "Make primary and clear the order draft")}
          to={routeFor(product, symbol) + "?tf=" + timeframe}
          onClick={event => {
            if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) promote();
          }}><IconArrowsExchange size={16}/>{t("设为主图", "Make primary")}</Link>}
      </>}
    </header>
    {!detail ? <Loading retry={failed ? () => void query.refetch() : undefined} />
      : !ready ? <p className="empty">{unavailable ? t("行情已过期，等待更新", "Waiting for a fresh quote") :
        t("暂无行情", "No market data")}</p>
      : <TradingChart compact market={quote} detail={detail} group={group} />}
  </section>;
}

export function Comparison({ desk, markets, detail, group, product }: {
  desk: Board; markets: Market[]; detail: Detail; group: ChartGroup; product: Product;
}) {
  const t = useT();
  const available = markets.filter(m => m.symbol !== detail.symbol && m.source !== "unavailable");
  const peers = comparisonMarkets(available, desk);
  function replace(index: number, next: string) {
    const symbols = peers.map((m, i) => i === index ? next : m.symbol);
    const hidden = desk.peers.slice(peers.length).filter(symbol => !symbols.includes(symbol));
    desk.patch({ peers: [...symbols, ...hidden] });
  }
  return <>{peers.map((m, i) => <Peer key={i}
    market={m} timeframe={detail.timeframe} group={group} product={product}
    promote={() => replace(i, detail.symbol)}
    select={<select aria-label={t("对比交易对", "Compare market") + " " + (i + 1)} value={m.symbol}
      onChange={e => replace(i, e.target.value)}>
      {available.filter(p => p === m || !peers.includes(p)).map(p =>
        <option key={p.symbol} value={p.symbol}>{pairName(p)}</option>)}
    </select>}
  />)}</>;
}
