import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { amount, tone, utc } from "./format";
import { useT } from "./language";
import { diagnosticSource } from "./locales/diagnostics";
import { platformText } from "./locales/strategyPlatform";
import { Loading } from "./ui";
import "./strategyPlatform.css";

type Release = { version: number | null; release: string | null; verified: boolean; realized_pnl: string | null };
type Totals = Release & { fees: string | null; fills: number };
type Fill = Release & {
  sequence: number; order_id: string; time: number; side: "BUY" | "SELL";
  price: string | null; quantity: string | null; fee: string | null; source: string | null; signal_at: number | null;
};
type Page = {
  plan_id: string; symbol: string; rows: Fill[]; releases: Totals[]; before: number | null; as_of: number;
};
type Scope = { owner: string; planId: string; symbol: string };

function ReleaseLabel({ item }: { item: Release }) {
  const w = platformText(useT());
  return item.verified && item.release && item.version
    ? <span className="release-id"><b>v{item.version}</b> <code>{item.release}</code></span>
    : <span className="gold">{w("unverified")}</span>;
}

function Results({ item }: { item: Release }) {
  const w = platformText(useT());
  return <div><dt>{w("realized")}</dt>
    <dd className={item.realized_pnl == null ? "" : tone(item.realized_pnl)}>{amount(item.realized_pnl)}</dd>
  </div>;
}

function PerformancePage({ owner, planId, symbol }: Scope) {
  const t = useT(), w = platformText(t);
  const [cursor, setCursor] = useState<{ before: number; as_of: number }>();
  const query = useQuery({
    queryKey: ["exchange", "strategyPerformance", owner, planId, symbol, cursor],
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Page>("/exchange/strategies/" + encodeURIComponent(planId) + "/performance",
        { params: cursor, signal, timeout: 10000 });
      if (data.plan_id !== planId || data.symbol !== symbol || !Number.isSafeInteger(data.as_of) ||
          (cursor && data.as_of !== cursor.as_of)) throw new Error("Strategy performance snapshot mismatch");
      return data;
    },
    gcTime: 0, retry: false, refetchOnWindowFocus: false,
  });
  const data = query.data;
  const reload = () => cursor ? setCursor(undefined) : void query.refetch();
  if (query.isError || query.isPaused) return <div>
    <p className="down" role="alert">{w("loadingFailed")}</p>
    <button type="button" className="outline" onClick={reload}>{w("latest")}</button>
  </div>;
  if (!data) return <Loading />;
  const fee = t("手续费", "Fee");
  return <>
    <header>
      <small>{data.as_of ? w("snapshot") + " #" + data.as_of + " · USDT" : w("empty")}</small>
      <button className="outline" disabled={query.isFetching} onClick={reload}>{w("latest")}</button>
    </header>
    {!!data.rows.length && <>
      <h3>{w("totals")}</h3>
      {data.releases.map(item => <article className="release-totals" key={item.release ?? "unknown"}>
        <ReleaseLabel item={item} />
        <dl>
          <div><dt>{t("成交笔数", "Trades")}</dt><dd>{item.fills}</dd></div>
          <div><dt>{fee}</dt><dd>{amount(item.fees)}</dd></div>
          <Results item={item} />
        </dl>
      </article>)}
      <h3>{w("details")} · UTC</h3>
      <div>{data.rows.map(fill => <article className="release-fill" key={fill.sequence}>
        <header>
          <strong>{fill.side === "BUY" ? t("买入", "Buy") : t("卖出", "Sell")} · {utc(fill.time, true)}</strong>
          <Link className="gold" to={"/orders?order_id=" + encodeURIComponent(fill.order_id)}>
            {w("receipt")} #{fill.sequence} →
          </Link>
        </header>
        <ReleaseLabel item={fill} />
        <dl>
          <div><dt>{w("net")}</dt><dd>{amount(fill.price)} × {amount(fill.quantity)}</dd></div>
          <div><dt>{fee}</dt><dd>{amount(fill.fee)}</dd></div>
          <Results item={fill} />
        </dl>
        <small>{diagnosticSource(fill.source, t)}
          {fill.signal_at != null && " · " + w("signal") + " " + utc(fill.signal_at, true)}</small>
      </article>)}</div>
    </>}
    {data.before != null && <button className="outline" disabled={query.isFetching}
      onClick={() => setCursor({ before: data.before!, as_of: data.as_of })}>{w("older")}</button>}
  </>;
}

export function StrategyPerformance(props: Scope) {
  const w = platformText(useT());
  const [open, setOpen] = useState(false);
  return <section className="panel strategy-performance" aria-label={w("attribution")}>
    <header>
      <h2>{w("attribution")}</h2>
      <button type="button" className="outline" aria-expanded={open}
        onClick={() => setOpen(!open)}>{w(open ? "close" : "open")}</button>
    </header>
    {open && <>
      <p>{w("method")}</p>
      <PerformancePage key={props.owner + "/" + props.planId} {...props} />
    </>}
  </section>;
}
