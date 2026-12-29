import { IconDownload } from "@tabler/icons-react";
import { api } from "../api/client";
import { downloadBlob, exportError } from "./CsvButton";
import { utc } from "./format";
import { useT } from "./language";
import { liveLabel, liveText } from "./locales/venues";
import { useSessionMutation } from "./sessionMutation";
import type { Acceptance } from "./venueModel";
import "./siteChecks.css";

const siteTime = (at: number | null) => at === null ? "—" : utc(at, true);

export function SiteChecks({ matrix }: { matrix: Acceptance }) {
  const t = useT(), w = liveText(t);
  const label = (id: string) => liveLabel("site_" + id, t);
  return <section className="panel site-checks">
    <div className="live-line">
      <h2>{w("siteTitle")}</h2>
      <strong className={matrix.complete ? "up" : "gold"}>
        {matrix.checks.filter(row => row.status === "passed").length} / {matrix.checks.length}
      </strong>
    </div>
    <p><strong className={matrix.complete ? "up" : "gold"}>
      {w(matrix.complete ? "siteReady" : "siteBlocked")}</strong> · {w("siteNote")}</p>
    {matrix.scope === "mismatch" && <p role="alert" className="down">{w("siteMismatch")}</p>}
    {!!matrix.blockers?.length && <p className="gold">{w("siteOutstanding")} · {matrix.blockers.map(label).join(" / ")}</p>}
    {matrix.checks.concat(matrix.emulator ? [{ ...matrix.emulator, id: "emulator" }] : []).map(row => {
      const status = <span className={row.status === "passed" ? "up" : row.status === "failed" ? "down" : "gold"}>
        {label(row.status)}
      </span>;
      if (!row.measured_at) return <div key={row.id} className="live-line">{label(row.id)}{status}</div>;
      return <details key={row.id}>
        <summary>{label(row.id)}{status}</summary>
        <p>{row.started_at ? siteTime(row.started_at) + " → " : ""}{siteTime(row.measured_at)} UTC · {label(row.disposition ?? "pending")}</p>
        <dl className="live-checks">{Object.entries(row.measures ?? {}).map(([key, value]) =>
          <div key={key}><dt>{label(key === "orders" ? "order_rows" : key)}</dt><dd>{value ?? "—"}</dd></div>)}</dl>
      </details>;
    })}
    {matrix.decision && <div className="live-line"><b>{w("siteDecision")}</b>
      <span>{label(matrix.decision)}{matrix.reviewed_at ? " · " + siteTime(matrix.reviewed_at) + " UTC" : ""}</span>
    </div>}
    {matrix.rollout && <div className="site-rollout">
      <div className="live-line"><b>{w("rolloutTitle")}</b>
        <strong className={matrix.rollout.state === "complete" ? "up" : "gold"}>
          {liveLabel("rollout_" + matrix.rollout.state, t)}
          {matrix.rollout.next_percent != null && " · " + matrix.rollout.next_percent + "%"}
        </strong>
      </div>
      <p>{w("rolloutNote")}</p>
      {matrix.rollout.stages.map(stage => <details key={stage.percent}>
        <summary>{stage.percent}% · {siteTime(stage.at)} UTC</summary>
        {!!stage.blockers.length && <p className="down">
          {stage.blockers.map(k => liveLabel("rollout_" + k, t)).join(" / ")}
        </p>}
        <dl className="live-checks">
          {(["measured_rps", "required_rps", "concurrency", "required_concurrency", "p95_ms", "limit_ms"] as const)
            .map(key => <div key={key}><dt>{label(key)}</dt><dd>{stage[key] ?? "—"}</dd></div>)}
        </dl>
      </details>)}
    </div>}
    {!!matrix.incidents?.length && <details>
      <summary>{w("siteIncidents")} · {matrix.incidents.length}</summary>
      {matrix.incidents.map((item, i) => <p key={i}>
        {label(item.check)} · {label(item.disposition)} · {siteTime(item.at)} UTC
        {item.resolved_at ? " → " + siteTime(item.resolved_at) + " UTC" : ""}
      </p>)}
    </details>}
  </section>;
}

export type OrderSample = {
  state: "waiting" | "measuring" | "draining" | "finished";
  seconds: number; requests: number; inflight: number; concurrency: number;
  errors: number; replays: number; p95_ms: number | null;
};

export function OrderWindow({ sample: s, canExport }: { sample: OrderSample; canExport: boolean }) {
  const t = useT(), w = liveText(t);
  const download = useSessionMutation({
    mutationFn: async () => (await api.get<Blob>("/exchange/admin/capacity.json", { responseType: "blob" })).data,
    onSuccess: data => downloadBlob(data, "capacity.json"),
  });
  return <section className="panel site-checks">
    <div className="live-line">
      <h2>{w("orderWindow")} · {s.seconds} s</h2>
      <strong role="status">{w(s.state)}</strong>
    </div>
    <p>{w("windowNote")}</p>
    <dl className="live-checks">
      {(["requests", "inflight", "concurrency", "errors", "replays", "p95_ms"] as const).map(key =>
        <div key={key}><dt>{liveLabel("site_" + key, t)}</dt><dd>{s[key] ?? "—"}</dd></div>)}
    </dl>
    {!!(s.errors || s.replays) && <p className="gold">{w("windowFailed")}</p>}
    {canExport && <button className="outline" disabled={s.state !== "finished" || download.isPending}
      onClick={() => download.mutate()}><IconDownload size={16} />{w("windowExport")}</button>}
    {download.isError && <p className="down" role="alert">{exportError(download.error, t)}</p>}
  </section>;
}
