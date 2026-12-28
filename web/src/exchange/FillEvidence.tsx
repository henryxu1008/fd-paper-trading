import { useState } from "react";
import Decimal from "decimal.js";
import { eventLabel, useT } from "./language";
import { serviceDeskText } from "./locales/serviceDesk";
import { amount, utc } from "./format";
import type { AnalyticsReport } from "./Analytics";

export type Breakdown = { kind: string; fills: number; traders: number; fees: string; missing_fees: number };
const Money = Decimal.clone({ precision: 48 });

export function balances(stats: Omit<Breakdown, "kind">, rows: Breakdown[]) {
  // Traders can appear under more than one ledger event. Only the additive
  // quantities can be reconciled from the anonymous breakdown.
  return rows.reduce((sum, row) => sum + row.fills, 0) === stats.fills &&
    rows.reduce((sum, row) => sum + row.missing_fees, 0) === stats.missing_fees &&
    rows.reduce((sum, row) => sum.plus(row.fees), new Money(0)).equals(stats.fees);
}

export function FillEvidence({ report }: { report: AnalyticsReport }) {
  const t = useT(), w = serviceDeskText(t);
  const [date, setDate] = useState("");
  const day = report.daily.find(row => String(row.day) === date);
  const rows = day?.fills_by_kind ?? report.fills_by_kind;
  const stats = day ?? report.totals;
  const match = balances(stats, rows);
  return <details className="gov-evidence">
    <summary>{w("evidence")} · <span className={match ? "up" : "down"}>{match ? w("matched") : w("mismatch")}</span></summary>
    <div className="gov-check">
      <select aria-label={w("scope")} value={date} onChange={e => setDate(e.target.value)}>
        <option value="">{w("whole")}</option>
        {[...report.daily].reverse().map(row => <option value={row.day} key={row.day}>{utc(row.day, true).slice(0, 10)} UTC</option>)}
      </select>
      <span>{amount(stats.fills)} {t("成交次数", "Fills")} · {stats.fees} USDT</span>
    </div>
    {rows.length ? <ul>{rows.map(row => <li key={row.kind}>
      <div>{Object.hasOwn(eventLabel, row.kind) && t(...eventLabel[row.kind as keyof typeof eventLabel])}
        <code>{row.kind}</code></div>
      <span>{t("成交账户", "Trading accounts")} <b>{row.traders}</b></span>
      <span>{t("成交次数", "Fills")} <b>{row.fills}</b></span>
      <span>{row.fees} USDT{row.missing_fees > 0 && <small className="gold">{w("feeGap")} · {row.missing_fees}</small>}</span>
    </li>)}</ul> : <p>{t("暂无记录", "No records yet")}</p>}
    <p>{w("dedupe")}</p>
    <p>{w("snapshot")} <code>{report.snapshot}</code></p>
  </details>;
}
