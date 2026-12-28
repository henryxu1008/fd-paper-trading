import { useRef, useState } from "react";
import Decimal from "decimal.js";
import { IconPlayerPause, IconPlayerPlay } from "@tabler/icons-react";
import { Dialog } from "./Dialog";
import { useExchange } from "./data";
import { amount, utc } from "./format";
import { useT } from "./language";
import { diagnosticReason } from "./locales/diagnostics";
import { platformText } from "./locales/strategyPlatform";
import { strategySummary } from "./strategyLabels";
import type { Action, CopyPlan } from "./types";
import "./strategyPlatform.css";

type Command = Extract<Action, { action: "strategy_portfolio" }>;
type Candidate = CopyPlan & { release: string; version: number };
type Review = { operation: Command["operation"]; sequence: number; candidates: Candidate[] };

function eligible(plan: CopyPlan): plan is Candidate {
  return plan.origin === "strategy" && !!plan.release && !!plan.version &&
    (plan.status === "RUNNING" || plan.status === "PAUSED");
}

function ReviewBatch({ review, close, plans, sequence }: {
  review: Review; close: () => void; plans: CopyPlan[]; sequence?: number;
}) {
  const t = useT(), w = platformText(t);
  const { busy, checking, unavailable, run, actionError } = useExchange();
  const [picked, setPicked] = useState<string[]>([]);
  const [failed, setFailed] = useState(false);
  const sending = useRef(false);
  const { candidates, operation } = review;
  const pausing = operation === "pause";
  const selected = candidates.filter(p => picked.includes(p.id));
  // A template edit or a no-fill decision may leave the ledger sequence unchanged.
  const changed = sequence !== review.sequence || candidates.some(p => !plans.some(current =>
    current.id === p.id && current.status === p.status && current.release === p.release && current.version === p.version &&
    current.last_bar === p.last_bar && current.publication_id === p.publication_id));
  const disabled = busy || checking || unavailable || changed || failed;
  async function submit() {
    if (sending.current || !selected.length || disabled) return;
    sending.current = true;
    const outcome = await run({
      action: "strategy_portfolio", operation, expected_sequence: review.sequence,
      plans: selected.map(({ id, release, last_bar }) => ({ id, release, last_bar })),
    });
    // A timeout is reconciled by the shared receipt UI, never by re-posting.
    if (outcome === "rejected") setFailed(true);
    else close();
  }
  return <Dialog title={w(operation)} close={close} busy={busy && !checking}>
    <div className="money-form portfolio-picker">
      <p>{w("pick")}</p>
      <fieldset disabled={disabled}>
        <label>
          <input type="checkbox" checked={picked.length === candidates.length}
            onChange={e => setPicked(e.target.checked ? candidates.map(p => p.id) : [])} />
          {w("all")}
        </label>
        {candidates.map(p => <label key={p.id}>
          <input type="checkbox" checked={picked.includes(p.id)}
            onChange={e => setPicked(e.target.checked ? [...picked, p.id] : picked.filter(id => id !== p.id))} />
          <span>
            <b>{p.symbol} · v{p.version} · {amount(p.budget)} USDT</b>
            <small>{p.alias && p.alias + " · "}{p.template && p.params && strategySummary(p.template, p.params, t)}
              {" · "}{p.id.slice(0, 8)}</small>
            <small>{t("已处理至", "Processed through")} {utc(p.last_bar, true)} UTC</small>
          </span>
        </label>)}
      </fieldset>
      <p>{w(pausing ? "pauseHint" : "resumeHint")}</p>
      {pausing && selected.some(p => p.publication_id) &&
        <p className="gold">{t("撤下、暂停或结束公开策略会让所有跟单计划退出。恢复策略后需重新发布。",
          "Removing, pausing or ending a published strategy makes all followers exit. Publish again after resuming.")}</p>}
      <div className="form-row">{w("selected")}<b>{selected.length} / {candidates.length}</b></div>
      {(changed || failed) && <p role="alert" className="down">{failed && actionError ? actionError : w("changed")}</p>}
      <button type="button" className="primary" disabled={disabled || !picked.length}
        onClick={() => void submit()}>{w(pausing ? "pauseConfirm" : "resumeConfirm")}</button>
    </div>
  </Dialog>;
}

export function StrategyPortfolio({ plans, sequence }: { plans: CopyPlan[]; sequence?: number }) {
  const t = useT(), w = platformText(t);
  const { busy, unavailable, refresh } = useExchange();
  const [review, setReview] = useState<Review>();
  const active = plans.filter(eligible);
  const running = active.filter(p => p.status === "RUNNING");
  const paused = active.filter(p => p.status === "PAUSED");
  const missing = sequence == null || active.length < plans.filter(p => ["RUNNING", "PAUSED"].includes(p.status)).length;
  const disabled = busy || unavailable || missing;
  const budget = plans.reduce((sum, p) => sum.plus(p.budget), new Decimal(0));
  const retry = plans.filter(p => p.diagnostics?.[0]?.reason === "EXECUTION_RETRY").length;
  return <section className="panel portfolio-controls" aria-label={w("batch")}>
    <div>
      <h2>{w("batch")}</h2>
      <small>{w("budget")} · {amount(budget.toFixed())} USDT</small>
      {retry > 0 && <p className="gold" role="status">{diagnosticReason("EXECUTION_RETRY", t)} ({retry})</p>}
    </div>
    {missing ? <div><small>{w("unavailable")}</small>
      <button type="button" className="outline" onClick={refresh}>{t("刷新", "Refresh")}</button></div> :
      <div className="portfolio-actions">
        <button type="button" className="outline" disabled={disabled || !running.length}
          onClick={() => setReview({ operation: "pause", sequence, candidates: running })}>
          <IconPlayerPause size={15} />{w("pause")} ({running.length})
        </button>
        <button type="button" className="outline" disabled={disabled || !paused.length}
          onClick={() => setReview({ operation: "resume", sequence, candidates: paused })}>
          <IconPlayerPlay size={15} />{w("resume")} ({paused.length})
        </button>
      </div>}
    {review && <ReviewBatch review={review} plans={plans} sequence={sequence} close={() => setReview(undefined)} />}
  </section>;
}
