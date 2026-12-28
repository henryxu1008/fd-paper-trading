import { useRef, useState, type FormEvent, type ReactNode } from "react";
import { IconRefresh, IconPlus } from "@tabler/icons-react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { words } from "./assistantText";
import { CurrentPassword } from "./PasswordForm";
import type { LiveOrder } from "./venueModel";
import { connectionText } from "./locales/connections";
import { Loading } from "./ui";
import { amount, seconds, slippage, utc } from "./format";
import { copyReason, localError, useT } from "./language";
import { strategySummary, templateName } from "./strategyLabels";
import { automationText } from "./locales/automation";
import { diagnosticText } from "./locales/diagnostics";
import { qualityText } from "./locales/executionQuality";
import { PlanDiagnostics } from "./PlanDiagnostics";
import { StrategyPerformance } from "./StrategyPerformance";
import type { CopyPlan, Portfolio, StrategySpec, Template } from "./types";
import "./strategyVersions.css";

type Version = StrategySpec & { version: number; digest: string; released: boolean; created_at: number };
type Operation = "shadow" | "stop" | "promote" | "rollback";
type Review = { operation: Operation; target: Version; review_id: string; current: number };
type Fill = {
  request_id: string; status: LiveOrder["status"]; matched: boolean; no_fill: boolean; price: string | null; quantity: string | null;
  slippage_bps: string | null; quantity_gap: string | null; delay_seconds: number | null; fees: Record<string, string>;
};
type Observation = {
  version: number; bar_end: number; release: string; shadow: boolean; digest: string; source: string; outcome: string;
  signal: string; close: string; backtest_qty: string; quantity: string; quantity_gap: string;
  price: string | null; slippage_bps: string | null; fee: string | null; live: Fill[];
  quality?: { signal_seconds: number | null; shadow_gap_bps: string | null; shadow_quantity_gap: string | null };
};
type History = {
  diagnostics?: CopyPlan["diagnostics"];
  plan_id: string; review_id: string; current: number; status: string; published: boolean; versions: Version[];
  shadow: null | { version: number; quantity: string; cash: string; selling: boolean; last_bar: number; missed_at: number | null };
  observations: Observation[]; before: number | null;
  changes: { kind: Operation | "save"; version: number; previous: number; at: number }[];
};
type Replay = { matched: boolean; bars: number; signal: string; digest: string };
export type CandidateEditor = { base: StrategySpec; save: (spec: StrategySpec) => void; disabled: boolean };

function Summary({ version }: { version: Version }) {
  const t = useT();
  return <div className="release-summary">
    <strong>v{version.version} · {strategySummary(version.template, version.params, t)}</strong>
    <span>{version.symbol} · {amount(version.params.quantity)} · {utc(version.created_at, true)} UTC</span>
  </div>;
}

function ConfirmRelease({ review, close, email, submit, disabled }: {
  review: Review; close: () => void; email: string; submit: (password?: string) => void; disabled: boolean;
}) {
  const t = useT(), w = automationText(t);
  const switching = review.operation === "promote" || review.operation === "rollback";
  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    const password = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement | null;
    const value = password?.value;
    if (password) password.value = "";
    submit(value);
  }
  return <Dialog title={w(review.operation)} close={close}>
    <form className="money-form credential-form release-confirm" onSubmit={confirm}>
      <Summary version={review.target} />
      <p>{w("current")} · v{review.current}</p>
      {switching ? <>
        <p>{w("releaseHint")}</p>
        <p className="gold">{w("grantHint")}</p>
        <CurrentPassword email={email} />
      </> : <>
        <p>{w("activeShadow")}</p>
        {review.operation === "shadow" && <p>{w("seedBar")}</p>}
      </>}
      {disabled && <p role="alert" className="down">{w("versionConflict")}</p>}
      <button className="primary" disabled={disabled}>{t("确认", "Confirm")} · {w(review.operation)}</button>
    </form>
  </Dialog>;
}

function Signal({ row, url }: { row: Observation; url: string }) {
  const t = useT(), w = automationText(t), q = qualityText(t);
  const [replay, setReplay] = useState<Replay>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function recalculate() {
    if (busy) return;
    setBusy(true); setError(""); setReplay(undefined);
    try {
      const { data } = await api.post<Replay>(url + "/replay", { release: row.release, bar_end: row.bar_end });
      setReplay({ ...data, matched: data.matched && data.digest === row.digest });
    } catch (err) {
      setError(localError(err, t));
    } finally {
      setBusy(false);
    }
  }
  return <article className="signal-observation">
    <header>
      <strong className={row.shadow ? "gold" : ""}>{w(row.shadow ? "trial" : "paper")} · v{row.version}</strong>
      <span>{w("bars")} · {utc(row.bar_end, true)} UTC</span>
      <button className="outline" disabled={busy} onClick={() => void recalculate()}>{w("replay")}</button>
    </header>
    <dl>
      <div><dt>{w("backtest")} · {w("closed")}</dt><dd>{amount(row.backtest_qty)} · {amount(row.close)}</dd></div>
      <div><dt>{w("signal")}</dt><dd>{amount(row.signal)}</dd></div>
      <div><dt>{w(row.shadow ? "trialFill" : "filled")}</dt>
        <dd>{amount(row.quantity)}{row.price && " @ " + amount(row.price)}</dd></div>
      <div><dt>{w("delta")}</dt><dd>{amount(row.quantity_gap)}</dd></div>
      <div><dt>{w("paperSlip")}</dt><dd>{slippage(row.slippage_bps)}</dd></div>
      <div><dt>{t("手续费", "Fee")}</dt><dd>{row.fee === null ? "—" : amount(row.fee) + " USDT"}</dd></div>
      {row.quality && <div><dt>{q("decision")}</dt><dd>{seconds(row.quality.signal_seconds)}</dd></div>}
      {row.shadow && row.quality && <>
        <div><dt>{q("shadowPrice")}</dt><dd>{slippage(row.quality.shadow_gap_bps)}</dd></div>
        <div><dt>{q("shadowSize")}</dt><dd>{amount(row.quality.shadow_quantity_gap)}</dd></div>
      </>}
    </dl>
    {row.outcome === "partial" && <p className="gold">{connectionText(t)("partial")}</p>}
    {copyReason[row.outcome] && <p className="gold">{t(...copyReason[row.outcome])}</p>}
    {!row.shadow && !row.live.length && <small>{w("noLive")}</small>}
    {row.live.map(fill => <details key={fill.request_id}>
      <summary>{w("live")} · {connectionText(t)(fill.status)}
        {fill.matched ? " · " + amount(fill.quantity) + " @ " + amount(fill.price) :
          " · " + w(fill.no_fill ? "noFill" : "receipt")}</summary>
      <Link className="gold" to={"/order-center?environment=live&q=" + encodeURIComponent(fill.request_id)}>
        {diagnosticText(t)("liveOrder")} → <code>{fill.request_id}</code>
      </Link>
      <dl>
        <div><dt>{w("liveSlip")}</dt><dd>{slippage(fill.slippage_bps)}</dd></div>
        <div><dt>{q("liveSize")}</dt><dd>{amount(fill.quantity_gap)}</dd></div>
        <div><dt>{w("actualDelay")}</dt><dd>{seconds(fill.delay_seconds)}</dd></div>
        {Object.entries(fill.fees).map(([asset, fee]) =>
          <div key={asset}><dt>{t("手续费", "Fee")}</dt><dd>{amount(fee)} {asset}</dd></div>)}
      </dl>
    </details>)}
    {error && <p role="alert" className="down">{error}</p>}
    {replay && <p role="status" className={replay.matched ? "up" : "down"}>
      {w(replay.matched ? "same" : "mismatch")} · {w("barCount")} {replay.bars} · {w("signal")} {amount(replay.signal)}
      <code>{replay.digest}</code>
    </p>}
  </article>;
}

type ArchivePage = {
  items: { id: string; symbol: string; template: Template; version: number; started_at: number }[];
  before: string | null;
};
type VersionProps = { user: Portfolio["user"]; editor: (options: CandidateEditor) => ReactNode };

export function StrategyVersions({ plans, user, editor }: VersionProps & { plans: CopyPlan[] }) {
  const t = useT(), w = automationText(t);
  const [params, setParams] = useSearchParams();
  const activeIds = plans.map(p => p.id);
  const archive = useInfiniteQuery({
    queryKey: ["exchange", "strategyArchive", user.id, activeIds],
    initialPageParam: null as string | null,
    queryFn: async ({ signal, pageParam }) => (await api.get<ArchivePage>("/exchange/strategies/archive",
      { signal, params: { before: pageParam ?? undefined } })).data,
    getNextPageParam: page => page.before,
    retry: false, gcTime: 0,
  });
  const stopped = archive.data?.pages.flatMap(page => page.items).filter(p => !activeIds.includes(p.id)) ?? [];
  const selected = params.get("plan") || activeIds[0] || stopped[0]?.id;
  const choose = (plan: string) => setParams({ tab: "versions", plan });
  const archived = stopped.some(p => p.id === selected);
  return <>
    {selected && <div className="strategy-picker">
      <label htmlFor="strategy-plan">{w("choose")}</label>
      <select id="strategy-plan" value={selected} onChange={e => choose(e.target.value)}>
        {!archived && !activeIds.includes(selected) && <option value={selected}>{selected.slice(0, 8)}</option>}
        {plans.map(p => <option key={p.id} value={p.id}>{p.symbol} · {p.template && templateName(p.template, t)} · {p.id.slice(0, 8)}</option>)}
        {!!stopped.length && <optgroup label={w("archive")}>
          {stopped.map(p => <option key={p.id} value={p.id}>
            {p.symbol} · {templateName(p.template, t)} · v{p.version} · {p.id.slice(0, 8)} · {utc(p.started_at, true)} UTC
          </option>)}
        </optgroup>}
      </select>
      {!archived && !!stopped.length && <button className="outline" onClick={() => choose(stopped[0].id)}>{w("archive")}</button>}
      {archive.hasNextPage && <button className="outline" disabled={archive.isFetching}
        onClick={() => void archive.fetchNextPage()}>{w("olderPlans")}</button>}
    </div>}
    {archive.isError || archive.isPaused ? <Loading retry={() => void archive.refetch()} />
      : archive.isPending && !selected && <Loading />}
    {selected ? <StrategyHistory key={user.id + "/" + selected} id={selected} user={user} editor={editor} />
      : archive.isSuccess && <div className="empty panel"><p>{w("createFirst")}</p>
        <button className="primary" onClick={() => setParams({})}>{t("策略回测", "Backtest")}</button></div>}
  </>;
}

function StrategyHistory({ id, user, editor }: VersionProps & { id: string }) {
  const t = useT(), w = automationText(t);
  const { unavailable, walletFailed, refresh } = useExchange();
  const url = "/exchange/strategies/" + encodeURIComponent(id);
  const [before, setBefore] = useState<number>();
  const cache = useQueryClient();
  const query = useQuery({
    queryKey: ["exchange", "versions", user.id, id, before],
    queryFn: async ({ signal }) => (await api.get<History>(url + "/versions", { signal, params: { before } })).data,
    retry: false, gcTime: 0, refetchInterval: 30000,
  });
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string>();
  const [review, setReview] = useState<Review>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const data = query.data;
  const current = data?.versions.find(v => v.version === data.current);
  if (!data || data.plan_id !== id || !current) return <>
    {query.error && <p role="alert" className="down">{localError(query.error, t)}</p>}
    <Loading retry={query.isError || query.isPaused ? () => void query.refetch() : undefined} />
  </>;
  const archived = data.status === "STOPPED";
  const trial = archived ? null : data.shadow;
  const locked = busy || unavailable || walletFailed || query.isError || query.isPaused ||
    !["RUNNING", "PAUSED"].includes(data.status);
  const open = (operation: Operation, target: Version) => {
    setError(""); setNotice("");
    setReview({ operation, target, review_id: data.review_id, current: data.current });
  };
  async function send(route: string, fields: object, expected: string) {
    if (locked || submitting.current || data?.review_id !== expected) return;
    submitting.current = true;
    setBusy(true); setReview(undefined); setNotice(""); setError("");
    const token = useAuth.getState().token;
    try {
      const result = await api.post<{version: number}>(url + "/" + route,
        { ...fields, request_id: crypto.randomUUID(), review_id: expected }, { timeout: 30000 });
      if (token !== useAuth.getState().token) return;
      setEditing(undefined); setBefore(undefined);
      setNotice(w("saved") + " · v" + result.data.version);
    } catch (err) {
      if (token === useAuth.getState().token) setError(localError(err, t));
    } finally {
      if (token === useAuth.getState().token) {
        refresh();
        await Promise.all([
          cache.invalidateQueries({ queryKey: ["exchange", "versions", user.id, id] }),
          cache.invalidateQueries({ queryKey: ["exchange", "portfolio", "venues", user.id] }),
        ]);
      }
      submitting.current = false;
      setBusy(false);
    }
  }
  return <div className="strategy-versions">
    <section className="panel">
      <header>
        <h2>{current.symbol} · {amount(current.budget)} USDT</h2>
        <div>
          {!walletFailed && !query.isError && !query.isPaused && <Link className="outline" to="/assistant"
            state={{ analysis: { owner: user.id, kind: "strategy", reference: id } }}>{words(t)("explainPlan")}</Link>}
          <button className="outline" disabled={busy || query.isFetching} onClick={() => void query.refetch()}>
            <IconRefresh size={16} />{t("刷新", "Refresh")}</button>
          {!archived && <button className="primary" disabled={locked} onClick={() => setEditing(editing ? undefined : data.review_id)}>
            <IconPlus size={16} />{editing ? w("cancel") : w("edit")}</button>}
        </div>
      </header>
      <p>{w(archived ? "readOnly" : "activeShadow")}</p>
      <PlanDiagnostics history={data.diagnostics} />
      {!archived && data.published && <p className="gold">{w("published")}</p>}
      {trial && <p className="gold">{w("trial")} · v{trial.version} · {amount(trial.cash)} USDT
        {" · "}{amount(trial.quantity)} {current.symbol.replace(/USDT$/, "")} · {utc(trial.last_bar, true)} UTC</p>}
      {trial?.selling && <p className="gold" role="status">{w("pendingExit")}</p>}
      {trial?.missed_at && <p className="gold" role="alert">{w("missed")} · {utc(trial.missed_at, true)} UTC</p>}
      {notice && <p className="up" role="status">{notice}</p>}
      {(error || query.isError) && <p className="down" role="alert">{error || localError(query.error, t)}</p>}
      {[...data.versions].reverse().map(v => {
        const active = data.current === v.version, shadow = trial?.version === v.version;
        const operation = v.released ? "rollback" : "promote";
        return <article key={v.version} className="strategy-release">
          <span className={active && !archived ? "up" : shadow ? "gold" : ""}>
            {w(active ? (archived ? "lastVersion" : "current") : shadow ? "trial" : v.released ? "previous" : "candidate")}</span>
          <Summary version={v} />
          {!archived && !active && <div>
            <button className="outline" disabled={locked || (!shadow && (!!trial || data.status !== "RUNNING"))}
              onClick={() => open(shadow ? "stop" : "shadow", v)}>{w(shadow ? "stop" : "shadow")}</button>
            <button className="outline" disabled={locked || data.published}
              onClick={() => open(operation, v)}>{w(operation)}</button>
          </div>}
        </article>;
      })}
      {data.changes.length > 0 && <details><summary>{w("log")}</summary>
        {data.changes.map((x, i) => <p key={i}>{utc(x.at, true)} UTC · {w(x.kind)} · v{x.version}</p>)}
      </details>}
    </section>
    {!archived && editing && <>
      <p className="gold">{editing !== data.review_id ? w("versionConflict") : w("useTest")}</p>
      {editor({ base: current, disabled: locked || editing !== data.review_id,
        save: draft => void send("versions", { template: draft.template, params: draft.params }, editing) })}
    </>}
    <StrategyPerformance owner={user.id} planId={id} symbol={current.symbol} />
    <section className="panel">
      <header><h2>{w("timeline")}</h2><span>4h · UTC</span></header>
      <p>{w("methodology")}</p>
      {data.observations.some(r => r.quality) && <small>{qualityText(t)("comparison")}</small>}
      {!data.observations.length && <p>{w(archived ? "noSignals" : "waiting")}</p>}
      {data.observations.map(row => <Signal key={row.release + row.bar_end} row={row} url={url} />)}
      <header>
        {before && <button className="outline" onClick={() => setBefore(undefined)}>{w("latest")}</button>}
        {data.before && <button className="outline" onClick={() => setBefore(data.before!)}>{w("older")}</button>}
      </header>
    </section>
    {!archived && review && <ConfirmRelease review={review} email={user.email} close={() => setReview(undefined)}
      disabled={locked || data.review_id !== review.review_id} submit={password => {
        const fields = { operation: review.operation, version: review.target.version };
        if (review.operation === "promote" || review.operation === "rollback") {
          void send("release", { ...fields, current_password: password }, review.review_id);
        } else void send("shadow", fields, review.review_id);
      }} />}
  </div>;
}
