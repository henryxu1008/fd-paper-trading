import { fmt, utc } from "./format";
import { health, provider } from "./historyData";
import { useT } from "./language";
import { trialHomeText } from "./locales/trialHome";
import { currentQuote } from "./marketSnapshot";
import type { Detail, Market } from "./types";

export function PublicFeedInfo() {
  const w = trialHomeText(useT());
  return <>
    <span>{w("sources")} · <a href="https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only"
      target="_blank" rel="noreferrer">Binance Spot</a> / gTrade FX / Hyperliquid xyz · {w("feedHint")}</span>
    <span className="feed-license">{w("license")} <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/"
      target="_blank" rel="noreferrer">CC BY-NC-SA 4.0</a></span>
  </>;
}

// Read age from the sampled feed. A fresh HTTP/WS frame can carry an old quote.
export function QuoteFeed({ market: m, stale, compact, showPerpLabel }: {
  market: Market; stale: boolean; compact?: boolean; showPerpLabel?: boolean;
}) {
  const t = useT();
  const name = provider(m.source, t);
  const perp = m.source === "hyperliquid_xyz";
  const pending = m.source === "waiting" || m.source === "unavailable" || !m.observed_at;
  const paused = stale || !currentQuote(m);
  const status = paused ? health(m, stale, t) : "";
  const age = m.age_seconds == null ? "" : m.age_seconds + "s";
  const source = perp ? (showPerpLabel ? "xyz " + trialHomeText(t)("perp") : "") : compact ? name.split(" ")[0] :
    m.source === "gtrade_fx" ? "gTrade " + trialHomeText(t)("fx") : name;
  const showAge = (source || status) && !(compact && paused);
  return <span className={"quote-feed" + (paused ? " down" : "")}
    title={[name, m.reference, status, m.observed_at ? utc(m.observed_at, true) + " UTC" : ""].filter(Boolean).join(" · ")}>
    {pending ? status : [source, status, showAge ? age : ""].filter(Boolean).join(" · ")}
  </span>;
}

export function FeedNote({ market, detail, stale }: { market: Market; detail: Detail; stale: boolean }) {
  const t = useT(), w = trialHomeText(t);
  const latest = detail.candles.at(-1);
  const markLabel = market.source === "hyperliquid_xyz" ? w("midpoint") :
    market.source === "gtrade_fx" ? w("fx") : t("标记价", "Mark");
  return <p className="feed-note">
    {market.source === "hyperliquid_xyz" && "Hyperliquid · "}
    <QuoteFeed market={market} stale={stale} showPerpLabel />
    {market.reference && " · " + market.reference}
    {!!market.observed_at && " · " + utc(market.observed_at, true) + " UTC"}
    {(stale || !currentQuote(market)) && <b className="down"> · {w("paused")}</b>}
    {detail.book_kind === "simulated" && <span className="contract-reference">{w("reference")}</span>}
    {market.source === "hyperliquid_xyz" && <span className="contract-reference">{w("contract")}</span>}
    <WindowNote market={market} />
    {latest && <span className="candle-comparison">
      {markLabel} <b>{market.observed_at ? fmt(market.mark_price ?? market.price, market.precision) : "—"}</b>
      {" · "}{w("latestBar")} <b>{fmt(latest.close, market.precision)}</b>
      {market.category !== "crypto" && " · " + w("candleLag")}
    </span>}
  </p>;
}

export function WindowNote({ market, compact = false }: { market: Market; compact?: boolean }) {
  const w = trialHomeText(useT());
  const stats = market.statistics;
  if (!stats || (compact && stats.status === "ready")) return null;
  const count = stats.status === "gap" ? " · " + stats.count + "/" + stats.expected : "";
  return <span className="contract-reference day-window">
    {stats.status === "ready" && stats.through ?
      [w("through") + " " + utc(stats.through, true) + " UTC", stats.interval, w("closedBars")].join(" · ") :
      w(stats.status === "ready" ? "waiting" : stats.status) + count}
    {!compact && market.source === "gtrade_fx" && " · " + w("noVolume")}
  </span>;
}
