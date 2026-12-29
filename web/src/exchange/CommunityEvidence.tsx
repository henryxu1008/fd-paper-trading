import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { amount, fmt, seconds, signed, slippage, tone, utc } from "./format";
import { useT } from "./language";
import { evidenceText } from "./locales/evidence";
import { Loading } from "./ui";
import "./communityEvidence.css";

export type Performance = { fills: number; exits: number; wins: number; realized_pct: number | null };
export type Assessment = { grade: "A" | "B" | "C" | null; sell_days: number; drawdown_pct: number | null };
type Daily = { day: number; fills: number; exits: number; contribution_pp: number | null; orders?: number[] };
type Evidence = {
  listing: string; days: number; as_of: number; leader?: string;
  performance: Performance; assessment: Assessment; daily: Daily[];
};
type Modal = { owner: string; close: () => void };
type Plan = { id: string; symbol: string; alias?: string };

function Unavailable({ refresh }: { refresh: () => void }) {
  const t = useT();
  return <div>
    <p role="alert" className="down">{evidenceText(t)("unavailable")}</p>
    <button type="button" className="outline" onClick={refresh}>{t("刷新", "Refresh")}</button>
  </div>;
}

function Order({ sequence }: { sequence: number }) {
  return <Link className="gold" to={"/orders?order_id=copy-" + sequence}>#{sequence} →</Link>;
}

export function Grade({ assessment }: { assessment: Assessment }) {
  const w = evidenceText(useT());
  return <>
    <div><dt>{w("rating")}</dt><dd>{assessment.grade ?? w("unrated")}</dd></div>
    <div><dt>{w("drawdown")}</dt><dd>
      {assessment.drawdown_pct == null ? "—" : fmt(assessment.drawdown_pct) + "%"}
    </dd></div>
    <div><dt>{w("sellDays")}</dt><dd>{assessment.sell_days}</dd></div>
  </>;
}

export function ReturnEvidence({ owner, row, days, close }: Modal & {
  row: { id: string; alias: string; mine: boolean }; days: string;
}) {
  const t = useT(), w = evidenceText(t);
  const query = useQuery({
    queryKey: ["exchange", "returnEvidence", owner, row.id, days],
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Evidence>("/exchange/traders/" + encodeURIComponent(row.id) + "/evidence",
        { params: { days }, signal, timeout: 10000 });
      if (data.listing !== row.id || data.days !== Number(days)) throw new Error("Wrong listing or window");
      return data;
    },
    gcTime: 0, retry: false, refetchInterval: 15000,
  });
  const result = query.data, pct = result?.performance.realized_pct;
  return <Dialog close={close} title={w("verify") + " · " + row.alias}>
    {query.isError || query.isPaused ? <Unavailable refresh={() => void query.refetch()} />
      : !result ? <Loading /> : <div className="community-evidence">
        <header>
          <strong>{days} {t("天", "days")}</strong>
          <small>{utc(result.as_of, true)} UTC</small>
        </header>
        <dl>
          <div><dt>{t("已实现回报率", "Realized return")}</dt>
            <dd className={tone(pct ?? 0)}>{pct == null ? "—" : signed(pct) + "%"}</dd></div>
          <div><dt>{t("成交 / 卖出", "Fills / sells")}</dt>
            <dd>{result.performance.fills} / {result.performance.exits}</dd></div>
          <Grade assessment={result.assessment} />
        </dl>
        {pct == null && result.performance.exits > 0 && <p className="down">{w("missing")}</p>}
        <p>{w("sample")} {w("rule")}</p>
        <p>{w("method")}</p>
        {!result.daily.length ? <p>{w("empty")}</p> : <>
          <h3>{w("earning")}</h3>
          <p>{w("daily")}</p>
          <div className="daily-contribution"><span>UTC</span><span>{t("成交 / 卖出", "Fills / sells")}</span><span>pp</span></div>
          {result.daily.map(day => <div key={day.day} className="daily-contribution">
            <time>{utc(day.day, true).slice(0, 10)}</time>
            <span>{day.fills} / {day.exits}</span>
            <strong className={tone(day.contribution_pp ?? 0)}>{day.contribution_pp == null ? "—" : signed(day.contribution_pp, 4)}</strong>
            {row.mine && !!day.orders?.length && <div>
              {w("orders")} {day.orders.map(seq => <Order key={seq} sequence={seq} />)}
              {day.fills > day.orders.length && result.leader && <Link className="gold"
                to={"/wallet?tab=history&section=copy&leader=" + encodeURIComponent(result.leader)}>{w("ledger")}</Link>}
            </div>}
          </div>)}
        </>}
      </div>}
  </Dialog>;
}

type Trigger = "SIGNAL" | "MIRROR" | "MANUAL" | "STOP_LOSS" | "TAKE_PROFIT" | "SOURCE_ENDED" | "OTHER";
type Group = { reason: Trigger; fills: number; exits: number; fees: string | null; realized: string | null };
type Receipt = {
  sequence: number; reason: Trigger; side: "BUY" | "SELL"; time: number; signal_seconds: number | null;
  quantity: string | null; price: string | null; fee: string | null; realized: string | null; slippage_bps: string | null;
};
type Attribution = {
  plan_id: string; as_of: number; before: number | null; groups: Group[]; items: Receipt[];
  comparison: { matched: number; mean_gap_bps: string; mean_lag_seconds: string } | null;
};

function CopyBreakdown({ owner, plan }: { owner: string; plan: Plan }) {
  const t = useT(), w = evidenceText(t);
  const [cursor, setCursor] = useState<{ before: number; as_of: number }>();
  const query = useQuery({
    queryKey: ["exchange", "copyAttribution", owner, plan.id, cursor],
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Attribution>("/exchange/copies/" + encodeURIComponent(plan.id) + "/attribution",
        { params: cursor, signal, timeout: 10000 });
      if (data.plan_id !== plan.id || (cursor && data.as_of !== cursor.as_of)) throw new Error("Wrong copy or ledger snapshot");
      return data;
    },
    retry: false, gcTime: 0, refetchInterval: 15000,
  });
  const refresh = () => cursor ? setCursor(undefined) : void query.refetch();
  if (query.isError || query.isPaused) return <Unavailable refresh={refresh} />;
  if (!query.data) return <Loading />;
  const { groups, comparison, items, as_of, before } = query.data;
  return <div className="community-evidence">
    <header>
      <strong>{plan.alias} · {plan.symbol}</strong>
      <button type="button" className="outline" onClick={refresh} disabled={query.isFetching}>
        {cursor ? w("latest") : t("刷新", "Refresh")}
      </button>
    </header>
    {!groups.length ? <p>{w("empty")}</p> : <>
      <h3>{w("byReason")} · USDT · #{as_of}</h3>
      {groups.map(group => <section key={group.reason}>
        <strong>{w(group.reason)}</strong>
        <dl>
          <div><dt>{t("成交 / 卖出", "Fills / sells")}</dt><dd>{group.fills} / {group.exits}</dd></div>
          <div><dt>{t("手续费", "Fee")}</dt><dd>{amount(group.fees)}</dd></div>
          <div><dt>{t("净损益", "Net P&L")}</dt><dd className={tone(group.realized ?? 0)}>
            {group.exits ? amount(group.realized) : "—"}</dd></div>
        </dl>
      </section>)}
      <p>{w("reasonHint")}</p>
      <h3>{w("signal")}</h3>
      {comparison ? <>
        <dl>
          <div><dt>{w("signal")}</dt><dd>{comparison.matched}</dd></div>
          <div><dt>{w("gap")}</dt><dd>{slippage(comparison.mean_gap_bps)}</dd></div>
          <div><dt>{w("lag")}</dt><dd>{seconds(comparison.mean_lag_seconds)}</dd></div>
        </dl>
        <p>{w("compare")}</p>
      </> : <p>{w("unavailableComparison")}</p>}
      <h3>{w("detail")} · UTC</h3>
      {items.map(item => <section key={item.sequence}>
        <header>
          <strong>{item.side === "BUY" ? t("买入", "Buy") : t("卖出", "Sell")} · {w(item.reason)}</strong>
          <Order sequence={item.sequence} />
        </header>
        <small>{utc(item.time, true)} · {amount(item.price)} × {amount(item.quantity)}</small>
        <dl>
          <div><dt>{t("手续费", "Fee")}</dt><dd>{amount(item.fee)}</dd></div>
          <div><dt>{t("净损益", "Net P&L")}</dt><dd>{amount(item.realized)}</dd></div>
          <div><dt>{w("slip")}</dt><dd>{slippage(item.slippage_bps)}</dd></div>
          {item.reason === "SIGNAL" && <div><dt>{w("delay")}</dt><dd>{seconds(item.signal_seconds)}</dd></div>}
        </dl>
      </section>)}
      {before != null && <button type="button" className="outline" onClick={() => setCursor({ before, as_of })}>{w("more")}</button>}
    </>}
  </div>;
}

type Archive = { items: (Plan & { started_at: number })[]; before: string | null };

export function AttributionDialog({ owner, plan, close }: Modal & { plan?: Plan }) {
  const w = evidenceText(useT());
  const [past, setPast] = useState<Plan>();
  const [before, setBefore] = useState<string>();
  const selected = plan ?? past;
  const archive = useQuery({
    queryKey: ["exchange", "copyArchive", owner, before],
    queryFn: async ({ signal }) => (await api.get<Archive>("/exchange/copies/archive",
      { params: { before }, signal, timeout: 10000 })).data,
    enabled: !selected, gcTime: 0, retry: false,
  });
  const data = archive.data;
  return <Dialog title={selected ? w("copy") : w("archive")} close={close}>
    {past && <button type="button" className="outline" onClick={() => setPast(undefined)}>← {w("archive")}</button>}
    {selected ? <CopyBreakdown key={selected.id} plan={selected} owner={owner} />
      : archive.isError || archive.isPaused ? <Unavailable refresh={() => void archive.refetch()} />
      : !data ? <Loading /> : <div className="community-evidence">
        {!data.items.length && <p>{w("none")}</p>}
        {data.items.map(item => <button type="button" className="outline" key={item.id} onClick={() => setPast(item)}>
          {item.alias} · {item.symbol} · {utc(item.started_at, true)} UTC →
        </button>)}
        <header>
          {before && <button type="button" className="outline" onClick={() => setBefore(undefined)}>{w("latest")}</button>}
          {data.before && <button type="button" className="outline" onClick={() => setBefore(data.before!)}>{w("more")}</button>}
        </header>
      </div>}
  </Dialog>;
}
