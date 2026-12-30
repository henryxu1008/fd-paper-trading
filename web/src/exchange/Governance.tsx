import { useState } from "react";
import { IconCalendarEvent, IconSpeakerphone } from "@tabler/icons-react";
import { AdminCommand } from "./AdminCommand";
import { useT } from "./language";
import { utc } from "./format";
import type { Portal, Publication } from "./portal";
import "./governance.css";

export type Content = { items: Publication[]; before: number | null; now: number };
type Settings = Portal["settings"];
type Edit = { settings: Settings } | { kind: Publication["kind"]; current?: Publication };
type ActionProps = { email: string; close: () => void; success: () => void };

function SettingsDialog({ settings, ...props }: ActionProps & { settings: Settings }) {
  const t = useT();
  const [draft, setDraft] = useState(settings);
  return <AdminCommand {...props} title={t("运营配置", "Venue settings")} endpoint="settings"
    disabled={settings.enrollment_open === draft.enrollment_open && settings.claims_open === draft.claims_open}
    prepare={() => ({ ...draft })}>
    <p>{t("对当前平台所有账户生效。已报名的用户仍可参赛，暂停领取不会清除已有奖励。",
      "Applies to this venue. Existing entries remain valid and paused claims retain accrued rewards.")}</p>
    {(["enrollment_open", "claims_open"] as const).map(key => <label className="gov-check" key={key}>
      <input type="checkbox" checked={draft[key]} onChange={e => setDraft({ ...draft, [key]: e.target.checked })} />
      {key === "enrollment_open" ? t("周赛报名", "Contest entry") : t("领取奖励和返佣", "Claim bonuses and rebates")}
    </label>)}
  </AdminCommand>;
}

const iso = (seconds: number) => new Date(seconds * 1000).toISOString().slice(0, 19);

function PublishDialog({ current, kind, now, ...props }: ActionProps & {
  kind: Publication["kind"]; current?: Publication; now: number;
}) {
  const t = useT();
  const [title, setTitle] = useState(current?.title ?? "");
  const [body, setBody] = useState(current?.body ?? "");
  const [from, setFrom] = useState(iso(current?.start ?? now - now % 60));
  const [to, setTo] = useState(iso(current?.end ?? now - now % 60 + 7 * 86400));
  const [published, setPublished] = useState(current?.published ?? false);
  const locked = kind === "activity" && !!current?.participants;
  function prepare() {
    const start = Date.parse(from + "Z") / 1000;
    const end = Date.parse(to + "Z") / 1000;
    if (!(start >= 0 && end > start && end <= 4102444800)) return t("结束时间必须晚于开始时间。", "The end must be after the start.");
    return { kind, title: title.trim(), body: body.trim(), start, end, published, revision: current?.revision };
  }
  return <AdminCommand {...props} title={kind === "activity" ? t("编辑活动", "Edit event") : t("编辑公告", "Edit announcement")}
    endpoint={current ? "content/" + current.id : "content"} disabled={!title.trim() || !body.trim()} prepare={prepare}>
    {locked && <p>{t("已有用户报名，仅可修改发布状态。", "People have joined. Only publication status can change.")}</p>}
    <fieldset className="money-form" disabled={locked}>
      <label>{t("标题", "Title")}
        <input required maxLength={100} value={title} onChange={e => setTitle(e.target.value)} />
      </label>
      <label>{t("正文", "Body")}
        <textarea className="gov-text" required rows={4} maxLength={1000} value={body} onChange={e => setBody(e.target.value)} />
      </label>
      <div className="gov-times">
        <label>{t("开始时间", "Start")} · UTC
          <input required type="datetime-local" step={1} min={iso(0)} max={iso(4102444800)} value={from} onChange={e => setFrom(e.target.value)} />
        </label>
        <label>{t("结束时间", "End")} · UTC
          <input required type="datetime-local" step={1} min={iso(0)} max={iso(4102444800)} value={to} onChange={e => setTo(e.target.value)} />
        </label>
      </div>
    </fieldset>
    <label className="gov-check">
      <input type="checkbox" checked={published} onChange={e => setPublished(e.target.checked)} />
      {t("在指定时段向登录用户发布", "Publish to signed-in users during this period")}
    </label>
    {!published && <p>{t("仅后台可见", "Visible to staff only")}</p>}
  </AdminCommand>;
}

export function Governance({ data, settings, email, refresh }: {
  data: Content; settings: Settings; email: string; refresh: () => void;
}) {
  const t = useT();
  const [edit, setEdit] = useState<Edit>();
  const props = { email, close: () => setEdit(undefined), success: () => { setEdit(undefined); refresh(); } };
  const state = (enabled: boolean) => enabled ? <b className="up">{t("开放中", "Open")}</b> : <b>{t("已暂停", "Paused")}</b>;
  return <section className="gov-board">
    <div className="gov-settings">
      <span>{t("周赛报名", "Contest entry")} {state(settings.enrollment_open)}</span>
      <span>{t("领取奖励和返佣", "Claim bonuses and rebates")} {state(settings.claims_open)}</span>
      <button className="outline" onClick={() => setEdit({ settings })}>{t("运营配置", "Venue settings")}</button>
    </div>
    <div className="gov-tools">
      <h2>{t("活动与公告", "Events and announcements")}</h2>
      <button className="outline" onClick={() => setEdit({ kind: "announcement" })}>
        <IconSpeakerphone size={17} />{t("新建公告", "New announcement")}
      </button>
      <button className="primary" onClick={() => setEdit({ kind: "activity" })}>
        <IconCalendarEvent size={17} />{t("新建活动", "New event")}
      </button>
    </div>
    {!data.items.length && <p className="empty">{t("暂无记录", "No records yet")}</p>}
    {data.items.map(item => {
      const active = item.published && data.now >= item.start && data.now < item.end;
      const status = !item.published ? t("仅后台可见", "Visible to staff only") :
        active ? t("发布中", "Published") : data.now < item.start ? t("待发布", "Scheduled") : t("已结束", "Ended");
      return <article className="gov-row" key={item.id}>
        <div>
          <div className="gov-tags">
            <b className={active ? "up" : ""}>{status}</b>
            <span>{item.kind === "activity" ? t("活动", "Event") : t("公告", "Announcement")} #{item.id}</span>
            {item.kind === "activity" && <span>{t("报名人数", "Sign-ups")} {item.participants}</span>}
          </div>
          <h3>{item.title}</h3>
          <p>{utc(item.start, true)} – {utc(item.end, true)} UTC</p>
        </div>
        <button className="outline" onClick={() => setEdit({ kind: item.kind, current: item })}>{t("编辑", "Edit")}</button>
      </article>;
    })}
    {edit && ("settings" in edit ? <SettingsDialog {...props} {...edit} /> : <PublishDialog {...props} {...edit} now={data.now} />)}
  </section>;
}
