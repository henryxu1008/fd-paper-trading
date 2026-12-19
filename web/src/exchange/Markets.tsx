import { useWatchGroup, WatchGroups } from "./WatchGroups";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { IconArrowRight, IconChevronRight, IconSearch, IconStar } from "@tabler/icons-react";
import { useExchange } from "./data";
import { categoryLabel, useT } from "./language";
import { categories, type Category, type Market } from "./types";
import { findMarkets, pairName, signed, tone } from "./format";
import { AssetIcon, Change, Closed, Loading, Quote, Star } from "./ui";

export function CategoryTabs({ value, onChange, trading = false, favorites = false }: {
  value: Category | "favorites";
  onChange: (category: Category | "favorites") => void;
  trading?: boolean;
  favorites?: boolean;
}) {
  const t = useT();
  const items: Category[] = trading ? ["commodities", "crypto", "stock", "forex"] : [...categories];
  return <div className="category-tabs" aria-label={t("行情分类", "Categories")}>
    {items.map(cat => <button key={cat} aria-pressed={cat === value}
      onClick={() => onChange(cat)}>{t(...categoryLabel[cat])}</button>)}
    {favorites && <button className="favorite-tab" aria-label={t("自选", "Favorites")}
      aria-pressed={value === "favorites"} onClick={() => onChange("favorites")}>
      <IconStar size={15} /><span>{t("自选", "Favorites")}</span>
    </button>}
  </div>;
}

function MarketRow({ market: m, home }: { market: Market; home: boolean }) {
  const t = useT();
  const units: Record<string, string> = { oz: t("盎司", "oz"), barrel: t("桶", "barrel"), lb: t("磅", "lb"), share: t("股", "share") };
  return <div className="market-row">
    <Link to={"/futures/" + m.symbol}>
      <AssetIcon market={m} size={44} />
      <div className="symbol-copy">
        <strong>{m.symbol === "USDJPY" ? "USDJPY" : m.base} <Closed market={m} /></strong>
        <small>{t(...categoryLabel[m.category])}{m.unit && " · " + (units[m.unit] ?? m.unit)}</small>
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
  const { snapshot, refresh, marketFailed } = useExchange();
  const watch = useWatchGroup();
  const [params, setParams] = useSearchParams();
  const [term, setTerm] = useState("");
  const cat = params.get("cat");
  const selected = !home && cat === "favorites" ? cat : categories.find(c => c === cat) ?? "commodities";
  const all = snapshot?.markets ?? [];
  const matches = term.trim() ? findMarkets(all, term) :
    all.filter(m => selected === "favorites" ? watch.symbols.includes(m.symbol) : m.category === selected);

  return <section className={"panel market-overview " + (home ? "home-markets" : "all-markets")}>
    <div className="market-title">
      {home ? <div><h2>{t("市场行情", "Market overview")}</h2><p>{t("最新报价与 24 小时涨跌", "Quotes and 24h changes")}</p></div>
        : <><h1>{t("全部行情", "All markets")}</h1>
          <label className="filter-input"><IconSearch size={17} />
            <input type="search" placeholder={t("搜索全部交易对", "Search all pairs")} aria-label={t("搜索全部交易对", "Search all pairs")}
              value={term} onChange={e => setTerm(e.target.value)} />
          </label>
        </>}
    </div>
    <CategoryTabs value={selected} favorites={!home} onChange={value => {
      setTerm("");
      setParams({ cat: value }, { preventScrollReset: true });
    }} />
    {selected === "favorites" && <WatchGroups markets={all} value={watch.name} select={watch.select} />}
    {!snapshot ? <Loading retry={marketFailed ? refresh : undefined} /> :
      matches.length ? matches.map(m => <MarketRow key={m.symbol} market={m} home={home} />) :
      <p className="empty">{term ? t("没有匹配的交易对", "No matches") : t("点击交易对旁的星标加入自选。", "Star a pair to add it here.")}</p>}
    {home ? <div className="view-all"><Link to={"/markets?cat=" + selected} className="outline">
      {t("查看全部行情", "View all markets")} <IconArrowRight size={15} /></Link></div> :
      <div className="market-note">{t("UTC 周末仅加密货币开放新仓", "Only crypto accepts new weekend positions (UTC)")}</div>}
  </section>;
}

export function Trending() {
  const t = useT();
  const { snapshot } = useExchange();
  const sorted = (snapshot?.markets ?? []).filter(m => m.observed_at).sort((a, b) => b.change_pct - a.change_pct).slice(0, 5);
  return <section className="trending">
    <div><h3>{t("热门交易对", "Trending pairs")}</h3><span>{t("24 小时涨幅领先", "Top 24h gainers")}</span></div>
    <div className="trend-cards">
      {sorted.map(m => <Link className="panel trend-card" to={"/futures/" + m.symbol} key={m.symbol}>
        <AssetIcon market={m} size={30} />
        <div className="symbol-copy"><b>{pairName(m)}</b><small>{m.category === "crypto" ? m.name : t(m.name_zh, m.name)}</small></div>
        <div className="market-price"><b><Quote market={m} currency /></b>
          <span className={"price-diff " + tone(m.change_pct)}>{signed(m.change, m.precision)}</span>
          <Change market={m} />
        </div>
      </Link>)}
    </div>
  </section>;
}
