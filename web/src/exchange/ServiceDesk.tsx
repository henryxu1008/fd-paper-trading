import { useState } from "react";
import { IconChevronRight } from "@tabler/icons-react";
import { AdminCommand } from "./AdminCommand";
import { utc } from "./format";
import { useT } from "./language";
import { serviceDeskText } from "./locales/serviceDesk";

type Step = "acknowledge" | "handle" | "verify";
type Alert = {
  code: string; active: boolean; observable: boolean; status: "open" | "acknowledged" | "handled";
  revision: number; updated_at: number | null; actor: string | null; reason: string | null; next: Step | null;
};
export type Span = {
  id: string; trace: string; parent: string | null; operation: string; at: number; duration_ms: number;
  result: "ok" | "cancelled" | "rejected" | "error";
};
type Quality = {
  sampled: number; ok: number; cancelled: number; rejected: number; errors: number; p95_ms: number | null;
  oldest: number | null; newest: number | null; retained: number; capacity: number; truncated: boolean; items: Span[];
};
export type ServiceData = { incidents?: Alert[]; quality?: Quality };
export type MonitorAccess = { email: string; manage: boolean; exportMetrics: boolean; refresh: () => void };

export function IncidentBoard({ rows, labels, access }: {
  rows: Alert[]; labels: Record<string, string>; access: MonitorAccess;
}) {
  const w = serviceDeskText(useT());
  const [target, set] = useState<Alert>();
  const current = target && rows.find(row => row.code === target.code);
  const changed = !current || current.revision !== target?.revision || current.active !== target?.active ||
    current.observable !== target?.observable || current.next !== target?.next;
  const state = (row: Alert) => w(row.active ? "alert" : row.observable ? "clear" : "waiting");
  return <section className="ops-incidents" aria-label={w("incidents")}>
    <h2>{w("incidents")} · {rows.length}</h2>
    {!rows.length && <small>{w("idle")}</small>}
    {rows.map(row => <article key={row.code}>
      <div>
        <strong>{labels[row.code] ?? row.code}</strong> · <span className={row.active ? "down" : row.observable ? "up" : "gold"}>
          {state(row)}
        </span> · {w(row.status)}
        {row.updated_at != null && <small>#{row.revision} · {utc(row.updated_at, true)} UTC · {row.actor}</small>}
        {row.reason && <p>{row.reason}</p>}
      </div>
      {access.manage && row.next && <button type="button" className="outline" onClick={() => set(row)}>
        {w(`incident_${row.next}`)}
      </button>}
    </article>)}
    {access.manage && target?.next && <AdminCommand title={w(`incident_${target.next}`)} email={access.email}
      endpoint="incidents" disabled={changed} close={() => set(undefined)}
      prepare={() => ({ code: target.code, operation: target.next, revision: target.revision })}
      success={() => { set(undefined); access.refresh(); }}>
      <strong>{labels[target.code] ?? target.code} · {state(target)} · #{target.revision}</strong>
      <p>{w("note")}</p>
      {changed && <p className="down" role="alert">{w("review")}</p>}
    </AdminCommand>}
  </section>;
}

export function SpanList({ rows, open, selected = false }: {
  rows: Span[]; open: (trace: string) => void; selected?: boolean;
}) {
  const t = useT();
  const states = {
    ok: t("成功", "OK"), error: t("处理异常", "Errors"),
    cancelled: t("已取消", "Cancelled"), rejected: t("已拒绝", "Rejected"),
  };
  return <ol>{rows.map(span => <li key={span.id}>
    <button type="button" onClick={() => open(span.trace)} title={span.trace}>
      <time title={utc(span.at, true)}>{utc(span.at)} UTC</time>
      <code>{selected && span.parent && "↳ "}{span.operation}</code>
      <span className={span.result === "ok" ? "up" : "down"}>{states[span.result]}</span>
      <span>{span.duration_ms} ms</span>
      <small>{span.trace.slice(0, 10)}…</small><IconChevronRight size={15} />
    </button>
  </li>)}</ol>;
}

export function ServiceQuality({ value, inspect }: { value: Quality; inspect: (id: string) => void }) {
  const t = useT(), w = serviceDeskText(t);
  // While inspecting the evidence, keep both its denominator and rows fixed
  // across dashboard polls. Closing the list returns to the live sample.
  const [snapshot, set] = useState<Quality>();
  const q = snapshot ?? value;
  const fields = [
    [w("sample"), q.sampled], [w("p95"), q.p95_ms == null ? "—" : q.p95_ms + " ms"],
    [t("成功", "OK"), q.ok], [t("已拒绝", "Rejected"), q.rejected],
    [t("已取消", "Cancelled"), q.cancelled], [t("处理异常", "Errors"), q.errors],
  ];
  return <section className="ops-quality" aria-label={w("quality")}>
    <div className="runtime-tools">
      <h2>{w("quality")}</h2>
      {q.oldest != null && q.newest != null && <small>{utc(q.oldest, true)} – {utc(q.newest, true)} UTC</small>}
    </div>
    <dl>{fields.map(([label, data]) => <div key={label}><dt>{label}</dt><dd>{data}</dd></div>)}</dl>
    <p>{w("scopeNote")} {q.truncated && w("trim")}</p>
    {!q.sampled ? <small>{w("omitted")}</small> :
      <button className="outline runtime-expand" type="button" aria-expanded={!!snapshot}
        onClick={() => set(snapshot ? undefined : value)}>
        <IconChevronRight size={16} />{w("detail")} ({q.sampled})
      </button>}
    {snapshot && <div className="runtime-traces"><SpanList rows={q.items} open={inspect} /></div>}
  </section>;
}
