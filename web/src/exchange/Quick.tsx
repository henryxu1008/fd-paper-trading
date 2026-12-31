import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { IconAdjustments, IconChartLine, IconChevronDown, IconChevronRight, IconHistory } from "@tabler/icons-react";
import { useExchange } from "./data";
import { useT } from "./language";
import { Protected } from "./Wallet";
import { AssetIcon, Change, Loading, Quote } from "./ui";
import { fmt, pairName, utc } from "./format";
import { FeedNote } from "./QuoteFeed";
import { trialHomeText } from "./locales/trialHome";
import { pages } from "./routes";
import { useMedia } from "./useMedia";
import { useDiscipline } from "./disciplineState";
import OrderTicket from "./OrderTicket";
import { QuickEditor } from "./QuickEditor";
import { QuickPriceAlert } from "./QuickPriceAlert";
import { useQuickSettings } from "./quickSettings";
import type { Market, Snapshot } from "./types";
import "./quick.css";

const route = (symbol: string) => pages.quick + "/" + symbol;
const suggested = ["BTCUSDT", "ETHUSDT", "SOLUSDT"];

function Quotes({ market, snapshot }: { market: Market; snapshot: Snapshot }) {
  const t = useT();
  const { stale } = useExchange();
  const navigate = useNavigate();
  const wide = useMedia("(min-width: 840px)");
  const [expanded, show] = useState(false);
  // Keep the ticket mounted if the optional chart chunk cannot load on a weak connection.
  const chart = useQuery({
    queryKey: ["quick-chart"], queryFn: () => import("./QuickTrend"),
    enabled: wide || expanded, staleTime: Infinity,
  });
  const Trend = chart.data?.default;
  return <section className="quick-quote panel">
    <div className="quick-heading">
      <label>
        <AssetIcon market={market} size={27} />{pairName(market)}<IconChevronDown size={16} />
        <select aria-label={t("切换交易对", "Switch pair")} value={market.symbol}
          onChange={e => navigate(route(e.target.value), { replace: true })}>
          {snapshot.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
        </select>
      </label>
      <Link to={"/trade/" + market.symbol}>{t("专业终端", "Pro terminal")}<IconChevronRight size={16} /></Link>
    </div>
    <div className="quick-tick">
      <strong><Quote market={market} /></strong><Change market={market} />
      {!wide && <button type="button" aria-expanded={expanded} aria-controls="quick-trend"
        onClick={() => show(!expanded)}><IconChartLine size={20} />{t("分时图", "Line chart")}</button>}
    </div>
    {snapshot.source === "trial_quotes" && snapshot.detail && <FeedNote market={market} detail={snapshot.detail} stale={stale} />}
    <div id="quick-trend" hidden={!wide && !expanded}>
      {(wide || expanded) && snapshot.detail && (snapshot.source === "trial_quotes" && !snapshot.detail.candles.length
        ? <p className="empty">{trialHomeText(t)("noBars")}</p> : Trend
        ? <Trend candles={snapshot.detail.candles} precision={market.precision} />
        : <Loading retry={chart.isError ? () => void chart.refetch() : undefined} />)}
    </div>
    <div className="quick-spread">
      <span>{t("买一", "Bid")} <b className="up">{market.observed_at ? fmt(market.bid, market.precision) : "—"}</b></span>
      <span>{t("卖一", "Ask")} <b className="down">{market.observed_at ? fmt(market.ask, market.precision) : "—"}</b></span>
      {snapshot.source !== "trial_quotes" && <time>{utc(snapshot.time)} UTC</time>}
    </div>
  </section>;
}

function Workspace({ owner }: { owner: string }) {
  const t = useT();
  const { symbol: requested } = useParams();
  const symbol = requested?.toUpperCase();
  const { snapshot, missingPair, marketFailed, walletFailed, refresh, placed, offline, busy } = useExchange();
  const settings = useQuickSettings(owner);
  const discipline = useDiscipline(owner);
  const [editing, edit] = useState(false);
  const prefs = settings.data;
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  if (symbol && (!/^[A-Z]{5,12}$/.test(symbol) || missingPair || (snapshot && !market))) {
    return <section className="empty">
      <h1>{t("找不到交易对", "Pair unavailable")}</h1>
      <Link to={pages.quick} className="primary">{t("快捷交易", "Quick trade")}</Link>
    </section>;
  }
  // Let the entry route read a newer default before choosing a pair. Once
  // selected, the URL pins the pair even if another phone edits its list.
  if (!prefs || !snapshot || (!symbol && settings.isFetching) || (symbol && snapshot.detail?.symbol !== symbol)) {
    return <Loading retry={settings.isError || marketFailed ? () => { refresh(); void settings.refetch(); } : undefined} />;
  }
  const symbols = prefs.symbols.length ? prefs.symbols : suggested;
  const pairs = symbols.filter(s => snapshot.markets.some(m => m.symbol === s));
  if (!pairs.length && snapshot.markets.length) pairs.push(snapshot.markets[0].symbol);
  if (!requested && pairs.length) return <Navigate to={route(pairs[0])} replace />;
  if (!market) return <Loading retry={refresh} />;
  const syncFailed = settings.isError || settings.isPaused;
  const latest = placed?.execution?.symbol === market.symbol && placed.execution.product === "spot" ? placed.id : undefined;
  return <div className="quick-desk">
    <div className="quick-title">
      <h1>{t("快捷交易", "Quick trade")}</h1>
      <span>{t("现货交易", "Spot trading")}</span>
      <button type="button" aria-haspopup="dialog" disabled={busy} onClick={() => edit(true)}>
        <IconAdjustments size={18} />{t("编辑", "Edit")}
      </button>
    </div>
    {syncFailed && !offline && <p className="quick-warning" role="alert">
      {t("快捷设置未同步，当前显示上次保存的档位。", "Shortcuts out of sync. Showing the last saved values.")}
      <button className="gold" onClick={() => void settings.refetch()}>{t("刷新", "Refresh")}</button>
    </p>}
    <nav aria-label={t("常用交易对", "Pinned pairs")} className="quick-tabs">
      {pairs.map(s => <Link key={s} to={route(s)} replace aria-current={s === symbol ? "page" : undefined}>
        {pairName(snapshot.markets.find(m => m.symbol === s)!)}
      </Link>)}
    </nav>
    <div className="quick-layout">
      <Quotes key={market.symbol} market={market} snapshot={snapshot} />
      <div className="quick-ticket">
        <OrderTicket product="spot" market={market} snapshot={snapshot}
          quickAmounts={prefs.amounts} blocked={discipline.data?.blocked?.[0]}
          verifying={discipline.isPending} retryRules={discipline.isError ? () => void discipline.refetch() : undefined} />
        <div className="quick-links">
          <Link to={pages.orders + "?product=spot&symbol=" + market.symbol}><IconHistory size={17} />
            {t("委托记录", "Order history")}</Link>
          {latest && <Link className="gold" to={pages.orders + "?order_id=" + encodeURIComponent(latest)}>
            {t("查看最近一单", "View last order")}<IconChevronRight size={16} /></Link>}
        </div>
      </div>
      <QuickPriceAlert market={market} owner={owner} />
    </div>
    {editing && <QuickEditor current={prefs} pairs={pairs} markets={snapshot.markets}
      unavailable={syncFailed || offline || walletFailed} close={() => edit(false)} refresh={() => void settings.refetch()} />}
  </div>;
}

export default function Quick() {
  return <Protected>{wallet => <Workspace key={wallet.user.id} owner={wallet.user.id} />}</Protected>;
}
