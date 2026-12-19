import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  MARKET_TIMEFRAMES, marketSymbol, readLocalBars, readLocalMarkets,
  type LocalMarketQuote, type MarketSymbol, type MarketTimeframe,
} from "../api/paperMarkets";
import { useUI } from "../store/ui";
import PaperMarketCandles from "./PaperMarketCandles";
import "./PaperMarketCenter.css";

const LABEL: Record<MarketSymbol, string> = { "BTC-USDT": "BTC/USDT", "XAU-USD": "XAU/USD" };
const NAME: Record<MarketSymbol, string> = { "BTC-USDT": "比特币", "XAU-USD": "黄金" };
const TF: Record<MarketTimeframe, string> = { "1m": "1 分钟", "5m": "5 分钟", "15m": "15 分钟", "1h": "1 小时", "1d": "日线" };
const quoteLabel = { fresh: "模拟报价可用", stale: "旧报价", unavailable: "暂无报价" };

function loadFavorites(key: string): MarketSymbol[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    return Array.isArray(saved) ? [...new Set(saved.filter(marketSymbol))] : [];
  } catch {
    return [];
  }
}

function matchesSearch(quote: LocalMarketQuote, query: string) {
  const normalized = query.toLowerCase().replace(/[\s/\-]/g, "");
  return [quote.symbol, quote.name, NAME[quote.symbol], quote.base_currency, quote.quote_currency]
    .some(part => part.toLowerCase().replace(/[\s/\-]/g, "").includes(normalized));
}

interface Props { onOpenPerpetual?: () => void }

export default function PaperMarketCenter(props: Props) {
  const accountId = useUI(s => s.activeAccountId);
  const [params] = useSearchParams();
  const symbol = params.get("symbol");
  const initialSymbol = marketSymbol(symbol) ? symbol : null;
  return <section className="market-center" aria-label="本机模拟行情中心">
    <header className="mc-panel mc-header">
      <div><h1>行情中心</h1><p>查报价、看 K 线，或进入 BTC 模拟永续。</p></div>
      <span className="mc-tag">本机合成行情 · 非实时市场</span>
    </header>
    {accountId ? <MarketView key={accountId + ":" + (initialSymbol ?? "")} accountId={accountId} initialSymbol={initialSymbol} {...props} /> :
      <section className="mc-panel"><p>请先选择或创建一个模拟账户。</p><Link to="/">返回账户首页</Link></section>}
  </section>;
}

function MarketView({ accountId, initialSymbol, onOpenPerpetual }: Props & { accountId: string; initialSymbol: MarketSymbol | null }) {
  const storageKey = "fd-local-paper-watchlist:" + accountId;
  const [favorites, setFavorites] = useState(() => loadFavorites(storageKey));
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [warning, setWarning] = useState("");
  const [search, setSearch] = useState("");
  const [selection, setSelection] = useState<MarketSymbol | null>(initialSymbol);
  const [timeframe, setTimeframe] = useState<MarketTimeframe>("1h");
  const market = useQuery({
    queryKey: ["paper-markets", accountId],
    queryFn: ({ signal }) => readLocalMarkets(accountId, signal),
    retry: false,
    refetchInterval: 30000,
  });
  const quotes = market.data ?? [];
  const filtered = quotes.filter(q => matchesSearch(q, search) && (!favoritesOnly || favorites.includes(q.symbol)));
  const selected = filtered.find(q => q.symbol === selection) ?? filtered[0];
  const frames = selected ? MARKET_TIMEFRAMES.filter(frame => selected.timeframes.includes(frame)) : [];
  const effective = frames.includes(timeframe) ? timeframe : frames[0];

  const candles = useQuery({
    // The catalogue determines which observed snapshot the chart represents.
    // Include the poll generation so same-second, same-price updates still reload OHLC.
    queryKey: ["paper-market-bars", accountId, selected?.symbol, effective,
      selected?.observed_at, selected?.mark_price, market.dataUpdatedAt],
    gcTime: 120000,
    queryFn: ({ signal }) => readLocalBars(accountId, selected!.symbol, effective!, signal),
    enabled: !!selected && !!effective && !market.isError,
    retry: false,
  });

  const latestClose = candles.data?.[candles.data.length - 1]?.close;
  // A chart request can cross a publication boundary after the catalogue response.
  // No client-side price substitution: wait for both server reads to agree.
  const chartMismatch = latestClose && selected?.mark_price !== null && selected?.mark_price !== undefined &&
    normalizedDecimal(latestClose) !== normalizedDecimal(selected.mark_price);

  function toggleFavorite(symbol: MarketSymbol) {
    const current = loadFavorites(storageKey);
    const updated = current.includes(symbol) ? current.filter(value => value !== symbol) : [...current, symbol];
    try {
      localStorage.setItem(storageKey, JSON.stringify(updated));
      setFavorites(updated);
      setWarning("");
    } catch {
      setWarning("此浏览器不能保存自选，未更新。");
    }
  }

  return <>
    <div className="mc-grid">
      <aside className="mc-panel mc-sidebar" aria-label="查找合成行情">
        <label className="mc-search">搜索交易对<input type="search" placeholder="BTC、XAU 或黄金" value={search} onChange={e => setSearch(e.target.value)} /></label>
        <div className="mc-actions">
          <button type="button" className="secondary" aria-pressed={!favoritesOnly} onClick={() => setFavoritesOnly(false)}>全部</button>
          <button type="button" className="secondary" aria-pressed={favoritesOnly} onClick={() => setFavoritesOnly(true)}>我的自选</button>
        </div>
        {warning && <p role="alert">{warning}</p>}
        {market.isPending ? <p role="status">正在读取合成报价…</p> :
          market.isError ? <p role="alert">暂时无法读取合成报价。</p> :
          !filtered.length ? <p>{favoritesOnly && !search ? "暂无自选，可切回全部添加。" : "没有匹配的交易对。"}</p> :
          <ul className="mc-symbols">
            {filtered.map(q => <li key={q.symbol}>
              <button className="mc-symbol secondary" type="button" aria-pressed={q.symbol === selected?.symbol} onClick={() => setSelection(q.symbol)}>
                <span>{LABEL[q.symbol]} <small className="mc-asset-name">{NAME[q.symbol]}</small></span>
                <span className="mc-symbol-price">{q.mark_price ?? "—"}</span>
              </button>
              <button className="mc-favorite secondary" type="button" aria-pressed={favorites.includes(q.symbol)}
                aria-label={"自选 " + LABEL[q.symbol]} onClick={() => toggleFavorite(q.symbol)}>{favorites.includes(q.symbol) ? "★" : "☆"}</button>
            </li>)}
          </ul>}
        <p>自选保存在此浏览器，按模拟账户区分。</p>
      </aside>
      <section className="mc-panel mc-detail" aria-label="合成行情详情">
        <div className="mc-header">
          <h2>{selected ? LABEL[selected.symbol] + " · " + NAME[selected.symbol] : "行情详情"}</h2>
          <button type="button" className="secondary" disabled={market.isFetching}
            onClick={() => { void market.refetch(); }}>更新行情</button>
        </div>
        {market.isError ? <p role="alert">未取得最新报价，请重新读取。</p> : selected && <>
          <Quote quote={selected} />
          <div className="mc-actions" aria-label="K 线周期">
            {frames.map(value => <button type="button" key={value} className="secondary"
              aria-pressed={effective === value} onClick={() => setTimeframe(value)}>{TF[value]}</button>)}
          </div>
          {candles.isError ? <p role="alert">无法读取此周期的 K 线。</p> :
            candles.isPending && effective ? <p role="status">正在读取 K 线…</p> :
            chartMismatch ? <p role="status">报价刚变化，等待 K 线与最新报价对齐。</p> :
            candles.data?.length && effective ? <>
              <PaperMarketCandles bars={candles.data} label={LABEL[selected.symbol] + " " + TF[effective] + " 合成 K 线"} />
              <LastBar bars={candles.data} />
            </> : <p>此交易对暂无 K 线。</p>}
          {selected.symbol === "BTC-USDT" ? <div className="mc-actions">
            {onOpenPerpetual ? <button type="button" onClick={onOpenPerpetual}>进入 BTC 模拟永续</button> :
              <Link to="/instruments/BTC-USD?market=perpetual">进入 BTC 模拟永续</Link>}
            {(!selected.can_trade || selected.quote_state !== "fresh") &&
              <p>此时不能下单；可进入永续，用模拟情景更新标记价。</p>}
          </div> : <div><p>黄金仅供查看，不支持模拟下单。</p>
            <p>本机教学时段：周一至周五 00:00–21:00 UTC，不代表真实交易所时段。</p></div>}
        </>}
      </section>
    </div>
  </>;
}

function Quote({ quote }: { quote: LocalMarketQuote }) {
  const change = quote.change_24h_pct;
  return <dl className="mc-quote" aria-label="当前模拟报价">
    <div><dt>标记价</dt><dd className="mc-last">{quote.mark_price ?? "—"}{quote.mark_price !== null && " " + quote.quote_currency}</dd></div>
    <div><dt>24 小时涨跌</dt><dd className={change === null ? "" : Number(change) > 0 ? "mc-positive" : Number(change) < 0 ? "mc-negative" : ""}>
      {change === null ? "—" : (Number(change) > 0 && !change.startsWith("+") ? "+" : "") + change + "%"}</dd></div>
    <div><dt>状态</dt><dd>{quote.market_state === "market_closed" ? "休市" : "开市"} · {quoteLabel[quote.quote_state]}</dd></div>
    <div><dt>报价时间</dt><dd>{quote.observed_at === null ? "—" : new Date(quote.observed_at * 1000).toLocaleString("zh-CN")}</dd></div>
  </dl>;
}

function normalizedDecimal(value: string) {
  return value.includes(".") ? value.replace(/0+$/, "").replace(/\.$/, "") : value;
}

function LastBar({ bars }: { bars: Awaited<ReturnType<typeof readLocalBars>> }) {
  const last = bars[bars.length - 1];
  return <p aria-label="最近一根 K 线">最近一根：开 {last.open} · 高 {last.high} · 低 {last.low} · 收 {last.close}</p>;
}
