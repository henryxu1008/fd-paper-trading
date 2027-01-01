import { useLayoutEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { IconChevronDown, IconArrowRight, IconArrowsExchange } from "@tabler/icons-react";
import { useExchange } from "./data";
import { IconBellPlus } from "@tabler/icons-react";
import { useT, productLabel } from "./language";
import { useTrial } from "./TrialProvider";
import { fmt, pairName, routeFor, tone, utc } from "./format";
import { provider } from "./historyData";
import { currentQuote } from "./marketSnapshot";
import { FeedNote, QuoteFeed } from "./QuoteFeed";
import { trialHomeText } from "./locales/trialHome";
import { AssetIcon, Change, Closed, Loading, Quote, Star } from "./ui";
import TradeJourney from "./TradeJourney";
import { Ticker } from "./Shell";
import { CategoryTabs } from "./Markets";
import { ChartGroup } from "./ChartPane";
import { WatchGroups, useWatchGroup } from "./WatchGroups";
import { TerminalTools, Comparison, useDesk } from "./Desk";
import TradingChart from "./TradingChart";
import { ticketSide, tradeSymbol } from "./routes";
import { OrderBook, remainingDetail } from "./OrderBook";
import OrderTicket from "./OrderTicket";
import { useTicketDraft } from "./ticketDraft";
import { AccountSwitch, ExternalAccount, useTradingAccount, type Directory } from "./TradingAccounts";
import { useDiscipline } from "./disciplineState";
import { Activity } from "./Wallet";
import { panelCount, panelTabs, type ActivityRequest } from "./activityModel";
import { useMedia } from "./useMedia";
import type { Category, Detail, Market, Product, Snapshot } from "./types";
import "./terminal.css";
import "./terminal-responsive.css";
import "./desk.css";

type Tab = "order" | "chart" | "book" | "markets" | "activity";
type Props = { product: Product; market: Market; snapshot: Snapshot; detail: Detail };

function Sidebar({ product, market, snapshot, onChoose }: Props & { onChoose: () => void }) {
  const t = useT();
  const { stale } = useExchange();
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
            <small>{m.category === "crypto" ? m.name : t(m.name_zh, m.name)}</small>
            {snapshot.source === "trial_quotes" && <QuoteFeed market={m} stale={stale} compact />}</div>
          <div className="market-price"><b><Quote market={m} /></b><Change market={m} /></div>
        </Link>)}
    </div>
  </aside>;
}

function OptionTrend({detail, show}: {detail: Props["detail"]; show:()=>void}) {
  const t=useT();
  const values=detail.candles.slice(-48).map(c=>Number(c.close));
  if(values.length<2 || !values.every(Number.isFinite))return null;
  const lo=Math.min(...values), hi=Math.max(...values);
  const points=values.map((v,i)=>[i*110/(values.length-1),hi===lo?20:36-32*(v-lo)/(hi-lo)]);
  const line=points.map(([x,y])=>x+","+y).join(" ");
  return <button type="button" className={"to-trend "+tone(values[values.length-1]-values[0])}
    aria-label={t("图表","Chart")+" · "+detail.timeframe} onClick={show}>
    <svg viewBox="0 0 116 40" aria-hidden="true">
      <polygon points={"0,40 "+line+" 110,40"} fill="currentColor" opacity=".09"/>
      <polyline points={line} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"/>
      <circle cx="110" cy={points[points.length-1][1]} r="3" fill="currentColor"/>
    </svg>
    <span>{detail.timeframe} ↗</span>
  </button>;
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
        <strong className={tone(m.change_pct ?? 0)}>{m.observed_at ? fmt(m.price, m.precision) : "—"}</strong>
        {m.quote} <Change market={m} />
      </div>
    </div>
    <dl className="pair-stats">
      <div><dt>{t("24h 最高价", "24h high")}</dt><dd>{m.observed_at ? fmt(m.high, m.precision) : "—"}</dd></div>
      <div><dt>{t("24h 最低价", "24h low")}</dt><dd>{m.observed_at ? fmt(m.low, m.precision) : "—"}</dd></div>
      <div><dt>{t("24h 成交量", "24h volume")}</dt><dd>{m.observed_at ? fmt(m.volume, 0) : "—"}</dd></div>
    </dl>
    <div className="pair-related">
      <span>{m.source === "yahoo_reference" ? m.reference :
        !m.source ? t("合成行情", "Synthetic") : m.observed_at ? provider(m.source, t) : t("无报价", "No quote")}
        {!!m.observed_at && " · " + utc(m.observed_at) + " UTC"}</span>
      <Link to={routeFor(next, m.symbol)}>{t(...productLabel[next])} <IconArrowRight size={14} /></Link>
    </div>
  </div>;
}

function Workspace(props: Props & { directory: Directory }) {
  const { product, snapshot, market, detail } = props;
  const t = useT();
  const { hash, search } = useLocation();
  const { signedIn, portfolio, busy, checking, walletFailed, stale, unavailable } = useExchange();
  const { directory } = props;
  const paper = directory.choice.kind === "paper";
  const owner = signedIn ? portfolio?.user.id : undefined;
  const discipline = useDiscipline(paper ? owner : undefined);
  const [current, setCurrent] = useState<Tab>("order");
  const [activityRequest, requestActivity] = useState<ActivityRequest>();
  const mobile = useMedia("(max-width: 820px)");
  const activity = paper && !!owner;
  const dedicated = mobile && activity && current === "activity";
  useLayoutEffect(() => {
    if (current === "activity" && !dedicated) setCurrent("order");
  }, [current, dedicated]);
  const { limit, setLimit, chartDraft, pickChart, resetDraft, revision } = useTicketDraft();
  const desk = useDesk(market, setCurrent, { owner, product, markets: snapshot.markets,
    timeframe: detail.timeframe, paper, onRestore: resetDraft });
  const group = useMemo(() => new ChartGroup(), [detail.timeframe, market.symbol]);
  const options = product === "options";
  const matching = paper && signedIn && !options && !walletFailed && portfolio?.source === snapshot.source
    ? portfolio.matching?.[market.symbol] : undefined;
  const executable = remainingDetail(detail, market, matching);
  const canPick = paper && signedIn && !options && currentQuote(market) && !busy && !checking && !stale && !unavailable;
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
    { id: "book", text: t("盘口", "Book") },
    { id: "activity", text: product === "futures" ? t("持仓", "Positions") : t("订单", "Orders") },
    { id: "markets", text: t("市场", "Markets") },
  ];
  const local = useTrial() === false;
  const selector = local && signedIn && portfolio && <AccountSwitch directory={directory} wallet={portfolio} busy={busy || checking} />;
  const ticket = paper ? <OrderTicket accountSwitch={selector} key={product === "futures" ? "contract" : revision} draftRevision={revision} chartDraft={chartDraft} product={product}
    snapshot={executable === detail ? snapshot : { ...snapshot, detail: executable }}
    market={market} limit={limit} setLimit={setLimit} blocked={discipline.data?.blocked?.[0]}
    verifying={discipline.isPending} retryRules={discipline.isError ? () => void discipline.refetch() : undefined} />
    : <ExternalAccount directory={directory} product={product} market={market} stale={walletFailed} />;
  const sideTicket = options || signedIn;
  const focusTicket = () => {
    setCurrent("order");
    requestAnimationFrame(() => document.getElementById("order")?.scrollIntoView({ block: "nearest" }));
  };
  return <div className={"workspace " + product + (signedIn ? " authenticated" : "")}
    data-timed={options && paper && !local || undefined} data-tab={current} data-rail={desk.rail} data-tape={desk.tape} data-charts={desk.count}>
    {!options && <Ticker product={product === "spot" ? "trade" : "futures"} />}
    <nav className="mobile-trade-tabs" aria-label={t("交易视图", "Trading views")}>
      {tabs.filter(tab => (!options || tab.id !== "book") && (activity || tab.id !== "activity")).map(tab => {
        const count = tab.id === "activity" && portfolio && !walletFailed && panelCount(portfolio, product, market.symbol);
        return <button key={tab.id} onClick={() => {
          if (tab.id === "activity" && current !== tab.id) requestActivity({ tab: panelTabs(product)[0] });
          setCurrent(tab.id);
        }} aria-pressed={tab.id === current}>
          {tab.id === "markets" && <IconArrowsExchange size={15} />}{tab.text}
          {!!count && <small className="tab-count">{count}</small>}
        </button>;
      })}
    </nav>
    <div className="trade-layout" ref={desk.grid}>
      <Sidebar {...props} onChoose={() => setCurrent("order")} />
      <div className="desk-gutter market-divider" />
      <div className="trade-center">
        <div className="to-quote">
          <PairHeader market={market} product={product} choose={() => setCurrent("markets")} />
          {mobile && options && paper && !local && current==="order" && !stale && !unavailable &&
            currentQuote(market) && detail.symbol===market.symbol && <OptionTrend detail={detail} show={()=>setCurrent("chart")}/>}
        </div>
        {paper && owner && <TradeJourney market={market} product={product} openOrders={() => {
          setCurrent(mobile ? "activity" : "order");
          requestActivity({ tab: options ? "options" : "orders", focusOrders: !options });
        }} goToTicket={() => {
          focusTicket();
          requestAnimationFrame(() => document.getElementById("order")?.focus({ preventScroll: true }));
        }} />}
        <TerminalTools desk={desk} options={options} />
        {snapshot.source === "trial_quotes" ? <FeedNote market={market} detail={detail} stale={stale} /> :
          market.source === "binance_spot" && <p className="feed-note" role="status">
          Binance Spot · {market.transport === "secondary" ? t("备用线路", "Backup feed") : t("主线路", "Primary feed")}
          {" · "}{utc(market.observed_at, true)} UTC
          {market.open && !market.depth_event_at && <b> · {t("盘口时间未核实，收盘策略等待新盘口",
            "Depth time unverified. Closed-bar strategies are waiting for a new book.")}</b>}
          {!market.open && <b className="down"> · {t("报价过期，暂停撮合", "Stale quote, matching paused")}</b>}
        </p>}
        {market.source === "yahoo_reference" && <p className="feed-note">{market.reference} · {t("延迟参考价，盘口为估算值", "Delayed reference, estimated depth")} · {utc(market.observed_at, true)} UTC</p>}
        <div className="chart-board">
        {snapshot.source !== "local_synthetic" && !detail.candles.length ? <p className="empty">
          {snapshot.source === "trial_quotes" ? trialHomeText(t)("noBars") :
            market.source === "unavailable" ? t("此指数仅在离线行情模式提供。", "Index available in offline mode only.") :
            t("等待外部行情，暂不显示 K 线。", "Waiting for public candles.")}
        </p> : <TradingChart draftRevision={revision} detail={detail} market={market} option={options} product={product}
          group={group} paper={paper} choose={canPick ? (price, mode) => {
            pickChart(price, mode); focusTicket();
          } : undefined} />}
        <Comparison desk={desk} markets={snapshot.markets} detail={detail} group={group} product={product} />
        </div>
        {!sideTicket && ticket}
      </div>
      <div className="desk-gutter ticket-divider" />
      <div className="trade-right">
        {!paper && selector}
        {sideTicket && ticket}
        {!options && <OrderBook market={market} detail={executable} queue={matching?.queue} adjusted={executable !== detail} choose={canPick ? price => {
          pickChart(price, "limit");
          focusTicket();
        } : undefined} />}
      </div>
    </div>
    {signedIn && paper && <Activity key={hash} product={product} symbol={market.symbol}
      request={activityRequest} dedicated={dedicated} />}
  </div>;
}

export default function Terminal({ product }: { product: Product }) {
  const { signedIn, portfolio } = useExchange();
  const owner = signedIn && portfolio ? portfolio.user.id : "";
  return <SessionDesk key={owner} owner={owner} product={product} />;
}

function SessionDesk({ owner, product }: { owner: string; product: Product }) {
  const { portfolio, resetBook, snapshot, missingPair, marketFailed, refresh } = useExchange();
  const directory = useTradingAccount(owner, resetBook);
  const t = useT();
  const symbol = tradeSymbol(useLocation().pathname);
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  if (missingPair || !symbol) {
    return <section className="empty"><h2>{t("未找到交易对", "Market not found")}</h2>
      <Link className="primary" to="/markets">{t("查看全部行情", "View all markets")}</Link>
    </section>;
  }
  if (!snapshot?.detail || !market || snapshot.detail.symbol !== symbol)
    return <Loading retry={marketFailed ? refresh : undefined} />;
  return <Workspace key={JSON.stringify([symbol, product, directory.choice, portfolio?.reset_at])} directory={directory}
    product={product} market={market} snapshot={snapshot} detail={snapshot.detail} />;
}
