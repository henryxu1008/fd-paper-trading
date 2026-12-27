import { useState } from "react";
import { IconArrowDown, IconArrowUp } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { fmt, pairName, utc } from "./format";
import { useT } from "./language";
import type { Detail, Level, Market } from "./types";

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

export function OrderBook({ market, detail, choose }: { market: Market; detail: Detail; choose?: (price: string) => void }) {
  const t = useT();
  const { book, trades } = detail;
  const [ticks, setTicks] = useState(1);
  const step = new Decimal(10).pow(-market.precision);
  const asks = groupLevels(book.asks, true, market.precision, ticks);
  const bids = groupLevels(book.bids, false, market.precision, ticks);
  const spread = book.asks.length && book.bids.length
    ? new Decimal(book.asks[0].price).minus(book.bids[0].price).toFixed(market.precision) : "—";
  const up = trades[0]?.side === "BUY";
  const props = { precision: market.precision, choose };
  return <div className="tape">
    <section className="panel order-book">
      <div className="book-header">
        <h3>{t("盘口", "Order book")} <small>{pairName(market)}</small></h3>
        <select aria-label={t("盘口聚合精度", "Depth grouping")} value={ticks} onChange={e => setTicks(Number(e.target.value))}>
          {[1, 10, 100].map(n => <option key={n} value={n}>{step.mul(n).toFixed()}</option>)}
        </select>
      </div>
      <div className="depth-row depth-title">
        <span>{t("价格", "Price")} ({market.quote})</span><span>{t("数量", "Size")} ({market.base})</span>
        <span>{t("累计", "Total")}</span>
      </div>
      <Depth levels={asks} asks {...props} />
      <div className={"depth-mark " + (up ? "up" : "down")}>{market.observed_at ? fmt(market.price, market.precision) : "—"}
        {up ? <IconArrowUp size={17} /> : <IconArrowDown size={17} />}
        <span>{market.quote} · {t("价差", "Spread")} {spread}</span>
      </div>
      <Depth levels={bids} {...props} />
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
