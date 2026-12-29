import { useState } from "react";
import { utc } from "./format";
import { useT } from "./language";
import { feedbackText } from "./locales/feedback";

export type Agent = { id: string; email: string };
export type Feedback = {
  created: number;
  first_response_at: number | null;
  due_at: number;
  overdue: boolean;
  resolved_at: number | null;
  closed_at: number | null;
  rating: number | null;
  batch?: string;
  assignee_id?: string | null;
};

export type Assignment = { action: "unassign" } | { action: "assign"; assignee_id?: string };

export function FeedbackTimeline({ data }: { data: Partial<Feedback> }) {
  const w = feedbackText(useT());
  const rows = [
    [w("submitted"), data.created],
    data.first_response_at ? [w("first"), data.first_response_at] : [w("due"), data.due_at],
    [w("resolved"), data.resolved_at],
    [w("closed"), data.closed_at],
  ] as const;
  return <dl className="feedback-timeline">
    {data.batch && <div><dt>{w("batch")}</dt><dd>{data.batch}</dd></div>}
    {rows.map(([label, time]) => typeof time === "number" && <div key={label}>
      <dt>{label} · UTC</dt><dd>{utc(time, true)}</dd>
    </div>)}
    {data.rating != null && <div><dt>{w("rating")}</dt><dd>{data.rating} / 5</dd></div>}
  </dl>;
}

export function AssignmentControls({ agents, assigned, owner, busy, send }: {
  agents: Agent[]; assigned: boolean; owner?: string | null; busy: boolean;
  send: (body: Assignment) => void;
}) {
  const w = feedbackText(useT());
  const [chosen, setChosen] = useState("");
  const current = agents.find(agent => agent.id === owner);
  const eligible = agents.filter(agent => agent.id !== owner);
  const selection = eligible.find(agent => agent.id === chosen);
  return <div className="feedback-assignment">
    {current && <span>{w("assigned")} · {current.email}</span>}
    {!!eligible.length && <>
      <select aria-label={w("choose")} disabled={busy} value={selection?.id ?? ""}
        onChange={event => setChosen(event.target.value)}>
        <option value="">{w("choose")}</option>
        {eligible.map(agent => <option key={agent.id} value={agent.id}>{agent.email}</option>)}
      </select>
      <button type="button" className="outline" disabled={busy || !selection}
        onClick={() => selection && send({ action: "assign", assignee_id: selection.id })}>{w("assign")}</button>
    </>}
    {assigned && <button type="button" className="text-action" disabled={busy}
      onClick={() => send({ action: "unassign" })}>{w("unassign")}</button>}
  </div>;
}

export function Survey({ busy, score, setScore }: { busy: boolean; score: number; setScore: (n: number) => void }) {
  const w = feedbackText(useT());
  return <div className="feedback-survey">
    <span>{w("survey")}</span>
    <label>{w("score")}<select disabled={busy} value={score} onChange={event => setScore(Number(event.target.value))}>
      <option value="0">{w("none")}</option>
      {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n} / 5</option>)}
    </select></label>
  </div>;
}
