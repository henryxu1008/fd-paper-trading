import { useState } from "react";
import { IconChartBar, IconChevronDown } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { fmt, seconds, slippage, utc } from "./format";
import { useT } from "./language";
import { qualityText } from "./locales/executionQuality";
import { orderText } from "./locales/orderCenter";
import { orderLists, path, type Filters, type OrderQuality, type QualityReport } from "./orderCenterModel";
import { Loading } from "./ui";

const windows = [["", "all"], ["7", "week"], ["30", "month"], ["90", "quarter"], ["365", "year"]] as const;
const percent = (value: string | null) => value == null ? "—" : fmt(value, 4, true) + "%";
const costTone = (bps: string | null) => bps == null ? undefined
  : Number(bps) > 0 ? "down" : Number(bps) < 0 ? "up" : undefined;
const units = { percent, seconds, slippage };
type Group = QualityReport["groups"][number];

function Average({ title, mean, unit }: {
  title: string; mean: Group["fill_pct"]; unit: keyof typeof units;
}) {
  return <div>
    <dt>{title}</dt>
    <dd><b className={unit === "slippage" ? costTone(mean.value) : undefined}>{units[unit](mean.value)}</b>{" "}
      <small>n = {mean.samples}</small></dd>
  </div>;
}

function GroupMetrics({ group }: { group: Group }) {
  const t = useT(), q = qualityText(t), origin = orderText(t)(group.origin);
  return <article className="oq-group" aria-label={origin}>
    <header>
      <span className={"oc-env " + group.origin}>{origin}</span>
      <strong>{q("orders")} {group.orders}</strong>
      <span>{q("attempts")} {group.cancel_attempts}</span>
      <span className={group.cancel_pending ? "gold" : undefined}>{q("pending")} {group.cancel_pending}</span>
      <span className={group.cancel_lost ? "down" : undefined}>{q("lost")} {group.cancel_lost}</span>
    </header>
    <dl>
      <Average title={q("fill")} mean={group.fill_pct} unit="percent" />
      <Average title={q("ack")} mean={group.ack_seconds} unit="seconds" />
      <Average title={q("firstFill")} mean={group.first_fill_seconds} unit="seconds" />
      <Average title={q("cancelRate")} mean={group.cancel_pct} unit="percent" />
      <Average title={q("cancel")} mean={group.cancel_seconds} unit="seconds" />
      {group.slippage.map(({ benchmark, bps }) =>
        <Average key={benchmark} title={q("slippage") + " · " + q(benchmark)} mean={bps} unit="slippage" />)}
      {!group.slippage.length && <div><dt>{q("slippage")}</dt><dd>—</dd></div>}
    </dl>
  </article>;
}

export function ExecutionReport({ owner, filters, stale }: { owner: string; filters: Filters; stale: boolean }) {
  const t = useT(), q = qualityText(t);
  const [open, setOpen] = useState(false);
  const [days, setDays] = useState("");
  // Follow the applied filters across pages. Use the list invalidation prefix so
  // original-order verification and manual refresh also refresh this report.
  const params = days ? { ...filters, window_days: Number(days) } : filters;
  const query = useQuery({
    queryKey: [...orderLists(owner), "quality", params], enabled: open && !stale, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<QualityReport>(path + "/quality", { signal, params })).data,
  });
  const data = query.data?.owner_id === owner ? query.data : undefined;
  const failed = query.isError || query.isPaused || !!query.data && !data;
  return <section className="panel oq-report" aria-label={q("report")}>
    <button className="oq-toggle" aria-expanded={open} aria-controls="oq-content" onClick={() => setOpen(!open)}>
      <IconChartBar size={18} aria-hidden />{q("report")}<small>{q("scope")}</small>
      <IconChevronDown size={18} aria-hidden />
    </button>
    <div id="oq-content" hidden={!open} aria-busy={query.isFetching}>
      {open && !stale && <>
        <div className="oq-toolbar">
          <label>{q("window")}<select value={days} onChange={e => setDays(e.target.value)}>
            {windows.map(([value, key]) => <option key={value} value={value}>{q(key)}</option>)}
          </select></label>
          {data && !failed && <time>{utc(data.as_of, true)} UTC</time>}
        </div>
        {failed ? <Loading retry={() => void query.refetch()} /> : !data ? <Loading /> : <>
          {data.truncated && <p className="gold">{q("truncated")} {data.limit}</p>}
          {!data.groups.length ? <p>{q("empty")}</p> : <>
            <p>{q("sample")} {q("slippageHint")}</p>
            {data.groups.map(group => <GroupMetrics key={group.origin} group={group} />)}
            <details><summary>{q("methodology")}</summary><p>{q("timeHint")}</p><p>{q("rateHint")}</p></details>
          </>}
        </>}
      </>}
    </div>
  </section>;
}

export function OrderMetrics({ quality, quote }: { quality: OrderQuality; quote: string }) {
  const q = qualityText(useT());
  const price = (value: string | null) => value == null ? "—" : value + " " + quote;
  return <details className="oq-order">
    <summary><strong>{q("detail")}</strong>
      <span>{q("fill")} {percent(quality.fill_pct)}</span>
      <span className={costTone(quality.slippage_bps)}>{q("slippage")} {slippage(quality.slippage_bps)}</span>
    </summary>
    <dl>
      <dt>{q("average")}</dt><dd>{price(quality.average_price)}</dd>
      {quality.benchmark && <><dt>{q(quality.benchmark)}</dt><dd>{price(quality.benchmark_price)}</dd></>}
      <dt>{q("signal")}</dt><dd>{seconds(quality.signal_seconds)}</dd>
      <dt>{q("ack")}</dt><dd>{seconds(quality.ack_seconds)}</dd>
      <dt>{q("firstFill")}</dt><dd>{seconds(quality.first_fill_seconds)}</dd>
      <dt>{q("outcome")}</dt><dd>{quality.cancel_outcome ? q(quality.cancel_outcome) : "—"}</dd>
      <dt>{q("cancel")}</dt><dd>{seconds(quality.cancel_seconds)}</dd>
    </dl>
    <p>{q("slippageHint")}</p>
  </details>;
}
