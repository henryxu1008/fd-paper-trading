import { useState } from "react";
import { Link } from "react-router-dom";
import { IconArrowDown, IconArrowUp } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { amount, fmt, pairName, utc } from "./format";
import { sideLabel, useT } from "./language";
import { trialHomeText } from "./locales/trialHome";
import type { Detail, Level, Market, MatchingBook } from "./types";

// A private frame can lead or lag the market feed. Never transfer debits
// between publications, or mutate the public snapshot in the query cache.
export function remainingDetail(detail: Detail, market: Market, matching?: MatchingBook): Detail {
  if (!matching || market.symbol !== detail.symbol) return detail;
  const at = market.sample ?? market.observed_at;
  function subtract(rows: Level[], used?: MatchingBook["asks"]): Level[] {
    if (!used || used.at !== at) return rows;
    const levels: Level[] = [];
    let total = new Decimal(0);
    for (const row of rows) {
      const available = new Decimal(row.quantity).minus(used.sizes[new Decimal(row.price).toFixed()] ?? 0);
      if (available.lte(0)) continue;
      total = total.plus(available);
      levels.push({ price: row.price, quantity: available.toNumber(), total: total.toNumber() });
    }
    return levels;
  }
  const asks = subtract(detail.book.asks, matching.asks);
  const bids = subtract(detail.book.bids, matching.bids);
  return asks === detail.book.asks && bids === detail.book.bids ? detail : { ...detail, book: { asks, bids } };
}

// Round away from the spread, including fractional ticks. Grouping changes
// the view only. Execution estimates always use the original depth.
export function groupLevels(levels: Level[], asks: boolean, precision: number, ticks: number): Level[] {
  if (ticks === 1) return levels;
  const step = new Decimal(10).pow(-precision).mul(ticks);
  const buckets = new Map<string, Decimal>();
  for (const row of levels) {
    const price = new Decimal(row.price).toNearest(step, asks ? Decimal.ROUND_UP : Decimal.ROUND_DOWN);
    if (!price.isPositive() || price.isZero()) continue;
    const key = price.toFixed(precision);
    buckets.set(key, (buckets.get(key) ?? new Decimal(0)).plus(row.quantity));
  }
  let total = new Decimal(0);
  return Array.from(buckets, ([price, size]) => {
    total = total.plus(size);
    return { price, quantity: size.toNumber(), total: total.toNumber() };
  });
}

function depthSize(value: number) {
  // A consumed last lot can be smaller than four decimal places.
  return fmt(value, value < 0.0001 ? 6 : 4);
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
        <span>{depthSize(level.quantity)}</span><span>{depthSize(level.total)}</span>
      </>;
      return choose ? <button key={i} type="button" className="depth-row"
        title={t("填入限价", "Use limit price")} onClick={() => choose(level.price)}>{contents}</button> :
        <div key={i} className="depth-row">{contents}</div>;
    })}
  </div>;
}

function Queue({ rows, market }: { rows: NonNullable<MatchingBook["queue"]>; market: Market }) {
  const t = useT();
  return <details className="personal-queue">
    <summary>{t("我的排队", "My queue")} · {rows.length}</summary>
    <p>{t("前方数量只统计本账户同方向、优先级更高的可见挂单。模拟市场排队量另列。",
      "Ahead counts my higher-priority visible orders on this side. Simulated external volume is shown separately.")}</p>
    <div>
      <div className="depth-row depth-title">
        <span>{t("限价", "Limit")}</span><span>{t("展示量", "Visible")}</span><span>{t("前方数量", "Ahead")}</span>
      </div>
      {rows.map(row => <div className="queue-entry" key={row.id}>
        <div className="depth-row">
          <span><Link className={row.side === "BUY" || row.side === "LONG" ? "up" : "down"}
            to={"/orders?order_id=" + encodeURIComponent(row.id)} title={t("订单详情", "Order details")}>
            {t(...sideLabel[row.side])} {fmt(row.price, market.precision)}
          </Link></span>
          <span>{amount(row.visible)}</span><span>{amount(row.ahead)}</span>
        </div>
        {Number(row.external) > 0 && <small>{t("模拟市场排队量", "Simulated queue ahead")} · {amount(row.external)} {market.base}</small>}
      </div>)}
    </div>
  </details>;
}

export function OrderBook({ market, detail, choose, queue, adjusted }: {
  market: Market; detail: Detail; choose?: (price: string) => void;
  queue?: MatchingBook["queue"]; adjusted?: boolean;
}) {
  const t = useT();
  const { book, trades } = detail;
  const [ticks, setTicks] = useState(1);
  const step = new Decimal(10).pow(-market.precision);
  const asks = groupLevels(book.asks, true, market.precision, ticks);
  const bids = groupLevels(book.bids, false, market.precision, ticks);
  const spread = book.asks.length && book.bids.length
    ? new Decimal(book.asks[0].price).minus(book.bids[0].price).toFixed(market.precision) : "—";
  const up = trades[0]?.side === "BUY";
  const simulated = detail.book_kind === "simulated";
  const props = { precision: market.precision, choose };
  return <div className="tape">
    <section className="panel order-book">
      <div className="book-header">
        <h3>{simulated ? trialHomeText(t)("book") : t("盘口", "Order book")} <small>{pairName(market)}</small></h3>
        <select aria-label={t("盘口聚合精度", "Depth grouping")} value={ticks} onChange={e => setTicks(Number(e.target.value))}>
          {[1, 10, 100].map(n => <option key={n} value={n}>{step.mul(n).toFixed()}</option>)}
        </select>
      </div>
      {adjusted && <small>{t("已扣除本账户用量", "Remaining depth for this account")}</small>}
      {!!queue?.length && <Queue market={market} rows={queue} />}
      <div className="depth-row depth-title">
        <span>{t("价格", "Price")} ({market.quote})</span><span>{t("数量", "Size")} ({market.base})</span>
        <span>{t("累计", "Total")}</span>
      </div>
      <Depth levels={asks} asks {...props} />
      <div className={"depth-mark " + (!trades.length ? "" : up ? "up" : "down")}>{market.observed_at ? fmt(market.price, market.precision) : "—"}
        {!!trades.length && (up ? <IconArrowUp size={17} /> : <IconArrowDown size={17} />)}
        <span>{market.quote} · {t("价差", "Spread")} {spread}</span>
      </div>
      <Depth levels={bids} {...props} />
    </section>
    {!simulated && <section className="panel recent">
      <h3>{t("最新成交", "Recent trades")}</h3>
      <div className="depth-row depth-title">
        <span>{t("价格", "Price")} ({market.quote})</span><span>{t("数量", "Size")} ({market.base})</span>
        <span>{t("时间", "Time")} (UTC)</span>
      </div>
      <div className="prints">
        {!trades.length && <p className="empty">{market.source === "hyperliquid_xyz" ?
          trialHomeText(t)("noPrints") : t("暂无逐笔成交", "No recent prints")}</p>}
        {trades.map(r => <div className="depth-row" key={r.serial ?? r.time}>
          <span className={r.side === "BUY" ? "up" : "down"}>{fmt(r.price, market.precision)}</span>
          <span>{fmt(r.quantity, 4)}</span><span>{utc(r.time)}</span>
        </div>)}
      </div>
    </section>}
  </div>;
}
