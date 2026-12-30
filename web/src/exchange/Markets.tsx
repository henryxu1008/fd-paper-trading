import { useWatchGroup, WatchGroups } from "./WatchGroups";
import { useId, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { IconArrowRight, IconChevronRight, IconSearch, IconStar } from "@tabler/icons-react";
import { useExchange } from "./data";
import { categoryLabel, productLabel, useT } from "./language";
import { categories, type Category, type Market, type Product } from "./types";
import { pairName, routeFor, signed, tone } from "./format";
import { initialFilters, MarketMap, rankedMove, ScannerTools, screenMarkets } from "./MarketScanner";
import { trialHomeText } from "./locales/trialHome";
import { AssetIcon, Change, Closed, Loading, Quote, Star } from "./ui";
import { QuoteFeed, WindowNote } from "./QuoteFeed";

export function CategoryTabs({ value, onChange, trading = false, favorites = false, showAll }: {
  value: Category | "favorites" | "all";
  showAll?: () => void;
  onChange: (category: Category | "favorites") => void;
  trading?: boolean;
  favorites?: boolean;
}) {
  const t = useT();
  const items: Category[] = trading ? ["commodities", "crypto", "stock", "forex"] : [...categories];
  return <div className="category-tabs" aria-label={t("行情分类", "Categories")}>
    {showAll && <button aria-pressed={value === "all"} onClick={showAll}>{t("全部", "All")}</button>}
    {items.map(cat => <button key={cat} aria-pressed={cat === value}
      onClick={() => onChange(cat)}>{t(...categoryLabel[cat])}</button>)}
    {favorites && <button className="favorite-tab" aria-label={t("自选", "Favorites")}
      aria-pressed={value === "favorites"} onClick={() => onChange("favorites")}>
      <IconStar size={15} /><span>{t("自选", "Favorites")}</span>
    </button>}
  </div>;
}

function MarketRow({ market: m, home, sources, stale, product }: { market: Market; product: Product; home: boolean; sources: boolean; stale: boolean }) {
  const t = useT();
  const units: Record<string, string> = { oz: t("盎司", "oz"), barrel: t("桶", "barrel"), lb: t("磅", "lb"), share: t("股", "share") };
  return <div className="market-row">
    <Link to={routeFor(product, m.symbol)}>
      <AssetIcon market={m} size={44} />
      <div className="symbol-copy">
        <strong>{m.symbol === "USDJPY" ? "USDJPY" : m.base} <Closed market={m} /></strong>
        <small>{t(...categoryLabel[m.category])}{m.unit && " · " + (units[m.unit] ?? m.unit)}</small>
        {sources && <QuoteFeed market={m} stale={stale} />}
        {sources && <WindowNote market={m} compact />}
      </div>
      {!home && <div className="asset-name">{t(m.name_zh, m.name)}</div>}
      <div className="market-price">
        <strong><Quote market={m} currency /></strong>
        <Change market={m} full />
      </div>
      {home && <IconChevronRight size={15} className="row-arrow" />}
    </Link>
    {!home && <Star market={m} />}
  </div>;
}

export function Markets({ home = false }: { home?: boolean }) {
  const t = useT();
  const { snapshot, refresh, marketFailed, stale } = useExchange();
  const watch = useWatchGroup();
  const [params, setParams] = useSearchParams();
  const name = useId();
  const product: Product = params.get("product") === "spot" ? "spot" : params.get("product") === "options" ? "options" : "futures";
  function choose(next: Product, category = selected) {
    const query = new URLSearchParams(params);
    if (category === "all") query.delete("cat");
    else query.set("cat", category);
    if (next === "futures") query.delete("product");
    else query.set("product", next);
    setParams(query, { preventScrollReset: true });
  }
  const [term, setTerm] = useState("");
  const [filters, setFilters] = useState(initialFilters);
  const cat = params.get("cat");
  const selected = !home && cat === "favorites" ? cat : categories.find(c => c === cat) ?? (home ? "commodities" : "all");
  const all = snapshot?.markets ?? [];
  const sources = snapshot?.source === "trial_quotes";
  const scope = selected === "all" ? all :
    all.filter(m => selected === "favorites" ? watch.symbols.includes(m.symbol) : m.category === selected);
  const matches = screenMarkets(scope, term, filters, stale);
  const w = trialHomeText(t);

  return <section className={"panel market-overview " + (home ? "home-markets" : "all-markets")}>
    <div className="market-title">
      {home ? <div><h2>{t("市场行情", "Market overview")}</h2><p>{t("最新报价与 24 小时涨跌", "Quotes and 24h changes")}</p></div>
        : <><h1>{t("全部行情", "All markets")}</h1>
          <Link className="outline" to="/data-center">{t("数据中心", "Data center")} <IconArrowRight size={15} /></Link>
          <label className="filter-input"><IconSearch size={17} />
            <input type="search" placeholder={t("搜索当前分类", "Search category")} aria-label={t("搜索当前分类", "Search category")}
              value={term} onChange={e => setTerm(e.target.value)} />
          </label>
        </>}
    </div>
    <div className="market-product" role="radiogroup" aria-label={t("打开交易产品", "Open trading product")}>
      {(["spot", "futures", "options"] as const).map(key => <label key={key}>
        <input type="radio" name={name} checked={product === key} onChange={() => choose(key)} />
        <span>{t(...productLabel[key])}</span>
      </label>)}
    </div>
    <CategoryTabs value={selected} favorites={!home} showAll={home ? undefined : () => {
      setTerm("");
      choose(product, "all");
    }} onChange={value => {
      setTerm("");
      choose(product, value);
    }} />
    {selected === "favorites" && <WatchGroups markets={all} value={watch.name} select={watch.select} />}
    {!home && snapshot && <ScannerTools filters={filters} set={setFilters} count={matches.length} stale={stale} />}
    {!home && sources && <div className="ranking-note">
      <strong>{w("scope")} {scope.filter(m => rankedMove(m, stale)).length}/{scope.length}</strong>
      <span>{w("scopeHint")}</span>
    </div>}
    {!snapshot ? <Loading retry={marketFailed ? refresh : undefined} /> :
      matches.length && filters.view !== "list" ? <MarketMap product={product} items={matches} movers={filters.view === "moves"} stale={stale} sources={sources} /> :
      matches.length ? matches.map(m => <MarketRow key={m.symbol} product={product} market={m} home={home} sources={sources} stale={stale} />) :
      <p className="empty">{selected === "favorites" && !scope.length ? t("点击交易对旁的星标加入自选。", "Star a pair to add it here.") : t("没有匹配的交易对", "No matches")}</p>}
    {home ? <div className="view-all"><Link to={"/markets?cat=" + selected + (product === "futures" ? "" : "&product=" + product)} className="outline">
      {t("查看全部行情", "View all markets")} <IconArrowRight size={15} /></Link></div> :
      <div className="market-note">{sources || snapshot?.source === "public"
        ? t("开市时间依交易日历而定，报价异常或过期时暂停交易。", "Sessions follow market calendars. Stale or anomalous quotes pause trading.")
        : t("UTC 周末仅加密货币开放新仓", "Only crypto accepts new weekend positions (UTC)")}</div>}
  </section>;
}

export function Trending() {
  const t = useT();
  const { snapshot, stale } = useExchange();
  const eligible = (snapshot?.markets ?? []).filter(m => rankedMove(m, stale));
  const sorted = [...eligible]
    .sort((a, b) => b.change_pct - a.change_pct).slice(0, 5);
  if (!sorted.length && snapshot?.source === "trial_quotes") return null;
  return <section className="trending">
    <div><h3>{t("热门交易对", "Trending pairs")}</h3><span>{t("24 小时涨幅领先", "Top 24h gainers")}
      {snapshot?.source === "trial_quotes" && " · " + trialHomeText(t)("scope") + " " + eligible.length + "/" + snapshot.markets.length}</span></div>
    <div className="trend-cards">
      {sorted.map(m => <Link className="panel trend-card" to={"/futures/" + m.symbol} key={m.symbol}>
        <AssetIcon market={m} size={30} />
        <div className="symbol-copy"><b>{pairName(m)}</b><small>{m.category === "crypto" ? m.name : t(m.name_zh, m.name)}</small>
          {snapshot?.source === "trial_quotes" && <QuoteFeed market={m} stale={stale} compact />}</div>
        <div className="market-price"><b><Quote market={m} currency /></b>
          {m.change != null && <span className={"price-diff " + tone(m.change_pct)}>{signed(m.change, m.precision)}</span>}
          <Change market={m} />
        </div>
      </Link>)}
    </div>
  </section>;
}
