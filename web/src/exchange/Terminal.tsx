import { useLayoutEffect, useMemo, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { IconChevronDown, IconArrowRight, IconArrowsExchange, IconArrowDown, IconArrowUp } from "@tabler/icons-react";
import { useExchange } from "./data";
import { IconBellPlus } from "@tabler/icons-react";
import { useT, productLabel } from "./language";
import { fmt, pairName, routeFor, tone, utc } from "./format";
import { AssetIcon, Change, Closed, Loading, Quote, Star } from "./ui";
import { Ticker } from "./Shell";
import { CategoryTabs } from "./Markets";
import { ChartGroup } from "./ChartPane";
import { WatchGroups, useWatchGroup } from "./WatchGroups";
import { TerminalTools, Comparison, useDesk } from "./Desk";
import TradingChart from "./TradingChart";
import { ticketSide } from "./routes";
import OrderTicket from "./OrderTicket";
import { useTicketDraft } from "./ticketDraft";
import { AccountSwitch, ExternalAccount, useTradingAccount, type Directory } from "./TradingAccounts";
import { useDiscipline } from "./disciplineState";
import { Activity } from "./Wallet";
import type { Category, Detail, Level, Market, Product, Snapshot } from "./types";
import "./terminal.css";
import "./terminal-responsive.css";
import "./desk.css";

type Tab = "order" | "chart" | "book" | "markets";
type Props = { product: Product; market: Market; snapshot: Snapshot; detail: Detail };

function Sidebar({ product, market, snapshot, onChoose }: Props & { onChoose: () => void }) {
  const t = useT();
  const [category, setCategory] = useState<Category | "favorites">(market.category);
  const watch = useWatchGroup();
  const matching = snapshot.markets.filter(m =>
    category === "favorites" ? watch.symbols.includes(m.symbol) : m.category === category);
  return <aside className="market-rail panel">
    <CategoryTabs trading favorites value={category} onChange={setCategory} />
    {category === "favorites" && <WatchGroups markets={snapshot.markets} value={watch.name} select={watch.select} />}
    <div className="pair-list">
      {!matching.length && <p className="empty">{t("点击交易对旁的星标加入自选。", "Star a pair to add it here.")}</p>}
      {matching.map(m =>
        <Link key={m.symbol} to={routeFor(product, m.symbol)} onClick={onChoose}
          aria-current={m.symbol === market.symbol ? "page" : undefined}>
          <AssetIcon market={m} size={30} />
          <div className="symbol-copy"><b>{m.symbol === "USDJPY" ? "USDJPY" : m.base}</b>
            <small>{m.category === "crypto" ? m.name : t(m.name_zh, m.name)}</small></div>
          <div className="market-price"><b><Quote market={m} /></b><Change market={m} /></div>
        </Link>)}
    </div>
  </aside>;
}

function PairHeader({ market: m, product, choose }: { market: Market; product: Product; choose: () => void }) {
  const t = useT();
  const next: Product = product === "spot" ? "futures" : product === "futures" ? "options" : "spot";
  return <div className="pair-head">
    <AssetIcon market={m} size={46} />
    <div className="pair-name">
      <h1><span>{pairName(m)}</span>
        <button className="choose-market" onClick={choose}>{pairName(m)} <IconChevronDown size={17} /></button>
        <small>{t(...productLabel[product])}</small>
        <Closed market={m} />
        <Star market={m} />
        <Link className="icon-button price-link" to={"/messages?symbol=" + m.symbol}
          aria-label={t("设置价格提醒", "Set price alert")} title={t("设置价格提醒", "Set price alert")}>
          <IconBellPlus size={18} />
        </Link>
      </h1>
      <div className="headline-price">
        <strong className={tone(m.change_pct)}>{m.observed_at ? fmt(m.price, m.precision) : "—"}</strong>
        {m.quote} <Change market={m} />
      </div>
    </div>
    <dl className="pair-stats">
      <div><dt>{t("24h 最高价", "24h high")}</dt><dd>{m.observed_at ? fmt(m.high, m.precision) : "—"}</dd></div>
      <div><dt>{t("24h 最低价", "24h low")}</dt><dd>{m.observed_at ? fmt(m.low, m.precision) : "—"}</dd></div>
      <div><dt>{t("24h 成交量", "24h volume")}</dt><dd>{m.observed_at ? fmt(m.volume, 0) : "—"}</dd></div>
    </dl>
    <div className="pair-related">
      <span>{m.source === "binance_spot" ? "Binance Spot" : m.source === "yahoo_reference" ? m.reference :
        m.source ? t("无报价", "No quote") : t("模拟行情", "Synthetic")}
        {!!m.observed_at && " · " + utc(m.observed_at) + " UTC"}</span>
      <Link to={routeFor(next, m.symbol)}>{t(...productLabel[next])} <IconArrowRight size={14} /></Link>
    </div>
  </div>;
}

function Depth({ levels, asks, precision, choose }: {
  levels: Level[]; asks?: boolean; precision: number; choose?: (price: string) => void;
}) {
  const t = useT();
  const total = levels[levels.length - 1]?.total || 1;
  return <div className={asks ? "ask-levels" : "bid-levels"}>
    {(asks ? [...levels].reverse() : levels).map((level, i) => {
      const contents = <>
        <i style={{ width: (level.total / total * 100) + "%" }} />
        <span className={asks ? "down" : "up"}>{fmt(level.price, precision)}</span>
        <span>{fmt(level.quantity, 4)}</span><span>{fmt(level.total, 4)}</span>
      </>;
      return choose ? <button key={i} type="button" className="depth-row"
        title={t("填入限价", "Use limit price")} onClick={() => choose(level.price)}>{contents}</button> :
        <div key={i} className="depth-row">{contents}</div>;
    })}
  </div>;
}

function OrderBook({ market, detail, choose }: { market: Market; detail: Detail; choose?: (price: string) => void }) {
  const t = useT();
  const { book, trades } = detail;
  const up = trades[0]?.side === "BUY";
  const props = { precision: market.precision, choose };
  return <div className="tape">
    <section className="panel order-book">
      <h3>{t("盘口", "Order book")} <small>{pairName(market)}</small></h3>
      <div className="depth-row depth-title">
        <span>{t("价格", "Price")} ({market.quote})</span><span>{t("数量", "Size")} ({market.base})</span>
        <span>{t("累计", "Total")}</span>
      </div>
      <Depth levels={book.asks} asks {...props} />
      <div className={"depth-mark " + (up ? "up" : "down")}>{market.observed_at ? fmt(market.price, market.precision) : "—"}
        {up ? <IconArrowUp size={17} /> : <IconArrowDown size={17} />}
        <span>{market.quote}</span>
      </div>
      <Depth levels={book.bids} {...props} />
    </section>
    <section className="panel recent">
      <h3>{t("最新成交", "Recent trades")}</h3>
      <div className="depth-row depth-title">
        <span>{t("价格", "Price")} ({market.quote})</span><span>{t("数量", "Size")} ({market.base})</span>
        <span>{t("时间", "Time")} (UTC)</span>
      </div>
      <div className="prints">
        {!trades.length && <p className="empty">{t("暂无逐笔成交", "No recent prints")}</p>}
        {trades.map(r => <div className="depth-row" key={r.serial ?? r.time}>
          <span className={r.side === "BUY" ? "up" : "down"}>{fmt(r.price, market.precision)}</span>
          <span>{fmt(r.quantity, 4)}</span><span>{utc(r.time)}</span>
        </div>)}
      </div>
    </section>
  </div>;
}

function Workspace(props: Props & { directory: Directory }) {
  const { product, snapshot, market, detail } = props;
  const t = useT();
  const { hash, search } = useLocation();
  const { signedIn, portfolio, busy, checking, walletFailed } = useExchange();
  const { directory } = props;
  const paper = directory.choice.kind === "paper";
  const owner = signedIn ? portfolio?.user.id : undefined;
  const discipline = useDiscipline(paper ? owner : undefined);
  const [current, setCurrent] = useState<Tab>("order");
  const { limit, setLimit, chartDraft, pickChart, resetDraft, revision } = useTicketDraft();
  const desk = useDesk(market, setCurrent, { owner, product, markets: snapshot.markets,
    timeframe: detail.timeframe, paper, onRestore: resetDraft });
  const group = useMemo(() => new ChartGroup(), [detail.timeframe, market.symbol]);
  const options = product === "options";
  const side = ticketSide(product, search);
  useLayoutEffect(() => {
    resetDraft();
    if (hash === "#order") {
      setCurrent("order");
      const frame = requestAnimationFrame(() => document.getElementById("order")?.scrollIntoView({ block: "nearest" }));
      return () => cancelAnimationFrame(frame);
    }
  }, [side, hash, resetDraft, detail.timeframe]);
  const tabs: { id: Tab; text: string }[] = [
    { id: "order", text: t("交易", "Trade") }, { id: "chart", text: t("图表", "Chart") },
    { id: "book", text: t("盘口", "Book") }, { id: "markets", text: t("市场", "Markets") },
  ];
  const ticket = paper ? <OrderTicket draftRevision={revision} chartDraft={chartDraft} product={product} snapshot={snapshot}
    market={market} limit={limit} setLimit={setLimit} blocked={discipline.isError ? undefined : discipline.data?.blocked[0]} />
    : <ExternalAccount directory={directory} product={product} market={market} stale={walletFailed} />;
  const sideTicket = options || signedIn;
  const focusTicket = () => {
    setCurrent("order");
    requestAnimationFrame(() => document.getElementById("order")?.scrollIntoView({ block: "nearest" }));
  };
  return <div className={"workspace " + product + (signedIn ? " authenticated" : "")}
    data-tab={current} data-rail={desk.rail} data-tape={desk.tape} data-charts={desk.count}>
    {!options && <Ticker product={product === "spot" ? "trade" : "futures"} />}
    <div className="mobile-trade-tabs">
      {tabs.filter(tab => !options || tab.id !== "book").map(tab =>
        <button key={tab.id} onClick={() => setCurrent(tab.id)} aria-pressed={tab.id === current}>
          {tab.id === "markets" && <IconArrowsExchange size={15} />}{tab.text}</button>)}
    </div>
    <div className="trade-layout" ref={desk.grid}>
      <Sidebar {...props} onChoose={() => setCurrent("order")} />
      <div className="desk-gutter market-divider" />
      <div className="trade-center">
        <PairHeader market={market} product={product} choose={() => setCurrent("markets")} />
        <TerminalTools desk={desk} options={options} />
        {market.source === "binance_spot" && <p className="feed-note" role="status">
          Binance Spot · {market.transport === "secondary" ? t("备用线路", "Backup feed") : t("主线路", "Primary feed")}
          {" · "}{utc(market.observed_at, true)} UTC
          {market.open && !market.depth_event_at && <b> · {t("盘口时间未核实，收盘策略等待新盘口",
            "Depth time unverified. Closed-bar strategies are waiting for a new book.")}</b>}
          {!market.open && <b className="down"> · {t("报价过期，暂停撮合", "Stale quote, matching paused")}</b>}
        </p>}
        {market.source === "yahoo_reference" && <p className="feed-note">{market.reference} · {t("延迟参考价，模拟盘口", "Delayed reference, simulated depth")} · {utc(market.observed_at, true)} UTC</p>}
        <div className="chart-board">
        {snapshot.source === "public" && !detail.candles.length ? <p className="empty">
          {market.source === "unavailable" ? t("此指数仅在离线练习场提供。", "Index available in offline mode only.") :
            t("等待外部行情，暂不显示 K 线。", "Waiting for public candles.")}
        </p> : <TradingChart draftRevision={revision} detail={detail} market={market} option={options} product={product}
          group={group} paper={paper} choose={paper && signedIn && !options ? (price, mode) => {
            pickChart(price, mode); focusTicket();
          } : undefined} />}
        <Comparison desk={desk} markets={snapshot.markets} detail={detail} group={group} product={product} />
        </div>
        {!sideTicket && ticket}
      </div>
      <div className="desk-gutter ticket-divider" />
      <div className="trade-right">
        {signedIn && portfolio && <AccountSwitch directory={directory} wallet={portfolio} busy={busy || checking} />}
        {sideTicket && ticket}
        {!options && <OrderBook market={market} detail={detail} choose={paper && signedIn ? price => {
          if (chartDraft) pickChart(price, "limit");
          else setLimit(price);
          focusTicket();
        } : undefined} />}
      </div>
    </div>
    {signedIn && paper && <Activity key={hash} product={product} symbol={market.symbol} />}
  </div>;
}

export default function Terminal({ product }: { product: Product }) {
  const { signedIn, portfolio } = useExchange();
  const owner = signedIn && portfolio ? portfolio.user.id : "";
  return <SessionDesk key={owner} owner={owner} product={product} />;
}

function SessionDesk({ owner, product }: { owner: string; product: Product }) {
  const directory = useTradingAccount(owner);
  const t = useT();
  const symbol = useParams().symbol?.toUpperCase();
  const { snapshot, missingPair, marketFailed, refresh } = useExchange();
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  if (missingPair || !symbol || !/^[A-Z]{5,12}$/.test(symbol)) {
    return <section className="empty"><h2>{t("未找到交易对", "Market not found")}</h2>
      <Link className="primary" to="/markets">{t("查看全部行情", "View all markets")}</Link>
    </section>;
  }
  if (!snapshot?.detail || !market || snapshot.detail.symbol !== symbol)
    return <Loading retry={marketFailed ? refresh : undefined} />;
  return <Workspace key={JSON.stringify([symbol, product, directory.choice])} directory={directory}
    product={product} market={market} snapshot={snapshot} detail={snapshot.detail} />;
}
