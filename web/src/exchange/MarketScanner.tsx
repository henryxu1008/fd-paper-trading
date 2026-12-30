import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { IconAdjustmentsHorizontal, IconInfoCircle, IconLayoutGrid, IconList, IconArrowsSort } from "@tabler/icons-react";
import { findMarkets, pairName, routeFor, signed, tone } from "./format";
import { useT } from "./language";
import { useMedia } from "./useMedia";
import { trialHomeText } from "./locales/trialHome";
import type { Market, Product } from "./types";
import { AssetIcon, Closed, Quote } from "./ui";
import { currentQuote } from "./marketSnapshot";
import { QuoteFeed } from "./QuoteFeed";
import "./scanner.css";

export type Filters = {
  view: "list" | "heat" | "moves";
  status: "all" | "open" | "closed";
  direction: "all" | "gainers" | "losers";
  threshold: number;
};
export const initialFilters: Filters = { view: "list", status: "all", direction: "all", threshold: 0 };

export function rankedMove(m: Market, stale: boolean): m is Market & { change_pct: number } {
  return !stale && currentQuote(m) && m.change_pct != null && Number.isFinite(m.change_pct) &&
    (!m.statistics || m.statistics.status === "ready");
}

// One projection of the existing quote stream for all three views. Unpriced
// symbols have a zero placeholder which must never be treated as a flat quote.
export function screenMarkets(markets: Market[], term: string, f: Filters, stale: boolean) {
  const items = findMarkets(markets, term).filter(m => {
    const current = currentQuote(m) && !stale;
    if (f.view === "moves" && !rankedMove(m, stale)) return false;
    if (f.status !== "all" && (f.status === "open") !== current) return false;
    if (!m.observed_at || m.change_pct == null) return f.view !== "moves" && f.direction === "all" && !f.threshold;
    if (f.direction === "gainers" && m.change_pct <= 0) return false;
    if (f.direction === "losers" && m.change_pct >= 0) return false;
    return Math.abs(m.change_pct) >= f.threshold;
  });
  if (f.view !== "list") items.sort((a, b) =>
    Number(!!b.observed_at) - Number(!!a.observed_at)
    || Number(b.change_pct != null) - Number(a.change_pct != null)
    || Math.abs(b.change_pct ?? 0) - Math.abs(a.change_pct ?? 0) || a.symbol.localeCompare(b.symbol));
  return items;
}

export function ScannerTools({ filters: f, set, count, stale, coverage }: {
  filters: Filters; set: (f: Filters) => void; count: number; stale: boolean; coverage?: string;
}) {
  const t = useT(), w = trialHomeText(t);
  const mobile = useMedia("(max-width: 740px)");
  const id = useId();
  const [expanded, expand] = useState(false);
  const [explain, toggle] = useState(false);
  const applied = Number(f.view !== "moves" && f.status !== "all") + Number(f.direction !== "all") + Number(f.threshold > 0);
  return <div className="scan-tools">
    <div className="scan-views">
      {([["list", IconList, t("列表", "List")], ["heat", IconLayoutGrid, t("热力图", "Heatmap")],
        ["moves", IconArrowsSort, t("异动排行", "Movers")]] as const).map(([view, Icon, label]) =>
        <button key={view} aria-pressed={f.view === view}
          onClick={() => set({ ...f, view, status: view === "moves" ? "open" : f.status })}>
          <Icon size={16} />{label}
        </button>)}
    </div>
    {mobile && <button type="button" className="outline scan-toggle" aria-controls={id} aria-expanded={expanded}
      aria-label={t("筛选行情", "Filter markets")} onClick={() => expand(!expanded)}>
      <IconAdjustmentsHorizontal size={18} />
      {!!applied && <b>{applied}</b>}
    </button>}
    <div className="scan-filters" id={id} hidden={mobile && !expanded}>
      <select aria-label={t("交易状态", "Market status")} value={f.status} disabled={f.view === "moves"}
        onChange={e => set({ ...f, status: e.target.value as Filters["status"] })}>
        <option value="all">{t("全部状态", "All states")}</option>
        <option value="open">{t("可交易", "Open")}</option>
        <option value="closed">{t("休市或暂停", "Closed or paused")}</option>
      </select>
      <select aria-label={t("涨跌方向", "Direction")} value={f.direction}
        onChange={e => set({ ...f, direction: e.target.value as Filters["direction"] })}>
        <option value="all">{t("全部涨跌", "All moves")}</option>
        <option value="gainers">{t("上涨", "Gainers")}</option>
        <option value="losers">{t("下跌", "Losers")}</option>
      </select>
      <select aria-label={t("最小涨跌幅", "Minimum absolute move")} value={f.threshold}
        onChange={e => set({ ...f, threshold: Number(e.target.value) })}>
        <option value="0">{t("不限幅度", "Any size")}</option>
        {[0.5, 1, 2, 5, 10].map(n => <option key={n} value={n}>≥ {n}%</option>)}
      </select>
      <button className="text-action" onClick={() => set({ ...initialFilters, view: f.view,
        status: f.view === "moves" ? "open" : "all" })}>{t("重置筛选", "Reset filters")}</button>
    </div>
    <small>{count} {t("个交易对", "pairs")} · {f.view === "moves" ?
      t("按可交易品种的 24 小时涨跌幅绝对值排序", "Open pairs ranked by absolute 24h move") :
      f.view === "heat" ? t("24 小时涨跌幅，颜色越深变动越大，灰色为休市或暂停", "24h move · stronger color for larger moves, gray for closed or paused") :
      t("24 小时涨跌幅", "24h change")}</small>
    {coverage && (mobile ? <>
      <button type="button" className="ranking-note" aria-expanded={explain} aria-controls={id + "-coverage"}
        onClick={() => toggle(!explain)}>{w("scope")} {coverage} <IconInfoCircle size={15} /></button>
      <span className="ranking-help" id={id + "-coverage"} hidden={!explain}>{w("scopeHint")}</span>
    </> : <div className="ranking-note"><strong>{w("scope")} {coverage}</strong><span>{w("scopeHint")}</span></div>)}
    {stale && <span className="down">{t("行情已过期，等待更新", "Quotes are stale. Waiting for updates.")}</span>}
  </div>;
}

export function MarketMap({ items, movers, stale, sources, product = "futures" }: { items: Market[]; product?: Product; movers: boolean; stale: boolean; sources?: boolean }) {
  const t = useT();
  return <div className={movers ? "move-board" : "heat-board"}>
    {items.map((m, index) => {
      const live = currentQuote(m) && !stale;
      const move = m.change_pct;
      const color = !live || !move ? "var(--raised)" : move > 0 ? "#06744e" : "#a52740";
      const heat = Math.min(100, 16 + 13 * Math.abs(move ?? 0)) + "%";
      return <Link to={routeFor(product, m.symbol)} key={m.symbol}
        style={!movers ? { background: "color-mix(in srgb, " + color + " " + heat + ", var(--panel))" } : undefined}>
        {movers && <span className="move-rank">{String(index + 1).padStart(2, "0")}</span>}
        <span className="scan-name"><AssetIcon market={m} size={22} />{pairName(m)}</span>
        <small><Quote market={m} /> {sources ? <QuoteFeed market={m} stale={stale} compact /> :
          !m.open ? <Closed market={m} /> : stale && t("暂停", "Paused")}</small>
        {movers && move != null && <i><span style={{ width: Math.abs(move) / (Math.abs(items[0].change_pct ?? 0) || 1) * 100 + "%",
          background: color }} /></i>}
        <strong className={movers && move != null ? tone(move) : ""}>{m.observed_at && move != null ? signed(move) + "%" : "—"}</strong>
      </Link>;
    })}
  </div>;
}
