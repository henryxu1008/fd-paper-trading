import { useEffect, useRef, useState } from "react";
import { IconArrowLeft, IconArrowUpRight, IconRefresh } from "@tabler/icons-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { connectionError } from "./connectionOrders";
import { venueError } from "./venueModel";
import { NativeSummary } from "./VenueNative";
import { utc } from "./format";
import { eventLabel, productLabel, sideLabel, useT } from "./language";
import { connectionText } from "./locales/connections";
import { orderText } from "./locales/orderCenter";
import { words } from "./assistantText";
import { Loading } from "./ui";
import { EvidenceTime, ExecutionDiagnostics, SourceOrder } from "./ExecutionDiagnostics";
import { diagnosticText } from "./locales/diagnostics";
import { executionReason } from "./executionReason";
import { OrderMetrics } from "./ExecutionQuality";
import { accountName, explanation, lookup, orderDetails, orderLists, originalPage, path, rowKey, sameSummary, status, type CenterOrder, type Detail } from "./orderCenterModel";

function OrderDiagnostics({ info }: { info: Detail }) {
  const t = useT(), w = diagnosticText(t);
  const trace = info.diagnostics;
  if (!trace) return null;
  const { reason, risks, next, steps, plan_id, source_order } = trace;
  const attention = info.order.attention;
  // The order warning already explains attention. Distinguish it from a
  // separate historical execution block when both records are present.
  const block = reason && (reason !== attention || !!risks?.length) && executionReason(reason, risks, t);
  return <ExecutionDiagnostics headline={<>
    {block && <strong className="gold">{block} </strong>}
    {next !== "none" && w(next)}
  </>}>
    <span>{w("scope")} {steps.some(step => step.stage === "risk" && step.state === "recorded") && w("admission")}</span>
    {plan_id && <span>{w("plan")} · <code>{plan_id}</code></span>}
    {source_order && <SourceOrder reference={source_order}>{w("sourceOrder")}</SourceOrder>}
    {!steps.length && <span>{w("evidence")}</span>}
    <ol>{steps.map(step => <li key={step.stage} data-state={step.state}>
      <div className="execution-line">
        <b>{w(step.stage)}</b>
        <strong data-state={step.state}>{w(step.state)}</strong>
      </div>
      {step.at != null && <EvidenceTime at={step.at} />}
      {step.reference && <code>{step.reference}</code>}
    </li>)}</ol>
  </ExecutionDiagnostics>;
}

function Timeline({ info }: { info: Detail }) {
  const t = useT(), w = orderText(t);
  return <>
    {!!info.amendments?.length && <>
      <h3>{w("amendments")}</h3>
      <ol className="oc-events">{info.amendments.map(a => <li key={a.request_id}>
        <div><b>{w(a.status)}</b><time>{utc(a.at, true)} UTC</time></div>
        <span>{a.previous.quantity} × {a.previous.price} → {a.proposed.quantity} × {a.proposed.price} {info.order.quote}</span>
        <small>{a.request_id}</small>
      </li>)}</ol>
    </>}
    <h3>{w("detail")} <span>{info.events.length} · UTC</span></h3>
    {!info.events.length && <p>{w("noEvents")}</p>}
    <ol className="oc-events">{info.events.map((e, i) => <li key={i} data-operation={e.operation}>
      <div><b>{e.operation === "ledger" ? (e.kind && t(...eventLabel[e.kind])) : w(e.operation)}</b>
        <time>{utc(e.at, true)}</time></div>
      {e.status && <span>{status(e.status, t)}{e.filled != null && " · " + w("cumulative") + " " + e.filled}</span>}
      {e.quantity != null && <span>{e.quantity}{e.price != null && " × " + e.price + " " + info.order.quote}</span>}
      {e.fee != null && <span> · {w("fees")} {e.fee} {e.fee_asset}</span>}
      {e.event_id && <small>#{e.event_id}</small>}
      {!!e.levels?.length && e.levels.length > 1 && <details>
        <summary>{w("fill")} · {e.levels.length}</summary>
        {e.levels.map((l, index) => <p key={index}>{l.quantity} × {l.price} {info.order.quote}</p>)}
      </details>}
    </li>)}</ol>
  </>;
}

export function OrderTimeline({ owner, item, stale, back, pin }: {
  owner: string; item: CenterOrder; stale: boolean; back: () => void; pin: (row: CenterOrder, focus?: boolean) => void;
}) {
  const t = useT(), w = orderText(t), label = connectionText(t);
  const key = rowKey(item);
  const cache = useQueryClient();
  const detailKey = [...orderDetails(owner), key];
  const matches = (detail?: Detail): detail is Detail =>
    detail?.owner_id === owner && rowKey(detail.order) === key && detail.order.environment === item.environment;
  const query = useQuery({
    queryKey: detailKey, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Detail>(path + "/" + key, { signal })).data,
    refetchInterval: result => matches(result.state.data) && result.state.data.order.busy ? 5000 : false,
  });
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string }>();
  const sending = useRef(false);
  const info = query.data;
  const valid = matches(info);
  const disabled = stale || query.isError || query.isPaused;
  const row = valid ? info.order : item;
  const original = originalPage(row), target = lookup(row);
  // A receipt can leave a filtered page. Keep it in view while the server
  // recomputes membership and the cursor. Polling must not open a mobile pane.
  const observed = useRef<CenterOrder>();
  useEffect(() => {
    if (!valid || query.isError || !info || observed.current === info.order) return;
    const previous = observed.current;
    observed.current = info.order;
    if (sending.current || sameSummary(item, info.order) || (previous && sameSummary(previous, info.order))) return;
    pin(info.order, false);
    void cache.invalidateQueries({ queryKey: orderLists(owner) });
  }, [cache, info, item, owner, pin, query.isError, valid]);

  async function recover() {
    if (sending.current || !valid || !target || disabled || row.busy) return;
    sending.current = true;
    // Pin while the user is viewing this order. A late response may update
    // the active list, never the selection or the new environment.
    pin(row);
    setPending(true);
    setResult(undefined);
    const token = useAuth.getState().token;
    try {
      await api.post(target, {}, { timeout: 60000 });
      if (token === useAuth.getState().token) setResult({ ok: true, message: w("verified") });
    } catch (e) {
      if (token === useAuth.getState().token)
        setResult({ ok: false, message: row.origin === "live" ? venueError(e, t) : connectionError(e, t) });
    } finally {
      if (token === useAuth.getState().token) await Promise.all([
        cache.invalidateQueries({ queryKey: detailKey, exact: true }),
        cache.invalidateQueries({ queryKey: orderLists(owner) }),
      ]);
      setPending(false);
      sending.current = false;
    }
  }
  return <aside id="order-timeline" className="panel oc-detail" aria-label={w("detail")}>
    <button className="text-action oc-back" onClick={back}><IconArrowLeft size={16} />{w("list")}</button>
    {!valid ? query.error || info ? <p role="alert" className="down">{w("stale")}</p>
      : <Loading retry={query.isPaused ? () => void query.refetch() : undefined} /> : <>
      <div className="oc-header">
        <h2>{row.symbol} <span>{t(...productLabel[row.product === "swap" ? "futures" : row.product])}</span></h2>
        <strong className={row.attention ? "gold" : row.active ? "" : "neutral"}>{status(row.status, t)}</strong>
      </div>
      <div className="oc-sub">
        <span className={"oc-env " + row.environment}>{w(row.environment)}</span>
        {row.side && <b>{t(...sideLabel[row.side])}</b>} · {w(row.source)}
      </div>
      {disabled && <p role="alert" className="down">{w("stale")}</p>}
      {row.attention && <p className="oc-warning">{explanation(row.attention, t)}</p>}
      <NativeSummary order={row} />
      <dl>
        {row.environment !== "paper" && <><dt>{w("identity")}</dt><dd>{accountName(row, t)}</dd></>}
        {row.current_account && row.current_account !== row.account &&
          <><dt>{w("renamed")}</dt><dd>{row.current_account}</dd></>}
        <dt>{t("成交 / 委托量", "Filled / Ordered")}</dt>
        <dd>{row.filled ?? "—"} / {row.quantity ?? "—"} {row.product === "swap" ? w("contracts") : ""}</dd>
        {row.price != null && <><dt>{t("价格", "Price")}</dt><dd>{row.price} {row.quote}</dd></>}
        {info.attributed != null && <><dt>{w("linked")}</dt><dd>{info.attributed}</dd></>}
        {info.opening_unitemized && <><dt>{w("openingUnitemized")}</dt><dd>{info.opening_unitemized}</dd></>}
        {!!info.fees.length && <><dt>{w("fees")}</dt>
          <dd>{info.fees.map(f => <div key={f.asset}>{f.amount} {f.asset}</div>)}</dd></>}
        {row.origin !== "imported" && <><dt>{w("full")}</dt><dd><code>{row.reference}</code></dd></>}
        {row.client_id && <><dt>{label("client")}</dt><dd><code>{row.client_id}</code></dd></>}
        {row.venue_order_id && <><dt>{label("remote")}</dt><dd><code>{row.venue_order_id}</code></dd></>}
      </dl>
      {row.origin === "imported" ? <p>{w("originalOnly")}</p> : target ? <p>{w("readOnly")}</p>
        : row.active && row.origin !== "paper" && row.attention !== "unbound" && <p className="gold">{w("unbound")}</p>}
      <div className="wallet-links">
        {row.origin === "paper" && !disabled && <Link className="outline" to="/assistant"
          state={{ analysis: { owner, kind: "order", reference: row.reference } }}>
          {words(t)("explainOrder")}<IconArrowUpRight size={16} /></Link>}
        {target && <button className="primary" disabled={pending || row.busy || disabled || query.isFetching} onClick={() => void recover()}>
          <IconRefresh size={16} />{w(row.busy || pending ? "busy" : "refresh")}</button>}
        {original && <Link className="outline" to={original}>{w("link")}<IconArrowUpRight size={16} /></Link>}
      </div>
      {result && <p className={result.ok ? "up" : "down"} role={result.ok ? "status" : "alert"}>{result.message}</p>}
      {!disabled && info.quality && <OrderMetrics quality={info.quality} quote={row.quote} />}
      <OrderDiagnostics info={info} />
      <Timeline info={info} />
    </>}
  </aside>;
}
