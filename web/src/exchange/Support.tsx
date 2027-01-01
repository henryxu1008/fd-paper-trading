import { usePortal } from "./portal";
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { IconChevronLeft, IconHeadset, IconMessageCircle, IconPlus, IconSend } from "@tabler/icons-react";
import { api } from "../api/client";
import { utc } from "./format";
import { errorCode, localError, useT } from "./language";
import { feedbackText } from "./locales/feedback";
import { fundingText } from "./locales/funding";
import { realFundingText } from "./locales/realFunding";
import { ModeRoute, useTrial } from "./TrialProvider";
import { pages } from "./routes";
import { AssignmentControls, FeedbackTimeline, Survey, type Agent, type Assignment, type Feedback } from "./SupportFeedback";
import { Loading } from "./ui";
import { Protected } from "./Wallet";
import "./support.css";

const queues = {
  trading: ["交易与订单", "Trading & orders"], account: ["账户与安全", "Account security"],
  assets: ["资金与奖励", "Funds & rewards"], other: ["其他问题", "Other"],
} satisfies Record<string, [string, string]>;
const states = {
  open: ["处理中", "Open"], resolved: ["已解决", "Resolved"], closed: ["已关闭", "Closed"],
} satisfies Record<string, [string, string]>;
type Category = keyof typeof queues | "onboarding" | "bug" | "suggestion";
type Ticket = Partial<Feedback> & {
  id: number; title: string; category: Category; state: keyof typeof states;
  updated: number; assigned: boolean; mine: boolean;
};
type Thread = Ticket & {
  messages: { id: number; text: string; time: number; staff: boolean;
    kind?: "message" | "followup" | "rating" | "resolve" | "close" | "reopen"; rating?: number | null }[];
  more: boolean; catchingUp?: boolean;
};
type List = { items: Ticket[]; more: boolean; agents?: Agent[]; batches?: string[] };
type Command = Assignment | { action: "close" | "reopen" } | { action: "reply" | "resolve" | "followup"; text: string }
  | { action: "rate"; rating: number; text?: string } | { title: string; category: string; text: string };
const unavailable = (err: unknown) => {
  const status = (err as { response?: { status?: number } })?.response?.status;
  return status === 403 || status === 404 || ["forbidden", "not_found"].includes(errorCode(err) ?? "");
};
const base = "/exchange/support";
const depositChatSubject = "USDT · 充值咨询";

function latest(thread?: Thread) {
  return thread?.messages[thread.messages.length - 1]?.id;
}

function append(current: Thread | undefined, page: Thread): Thread {
  if (!current) return page;
  // A poll and a reply can have the same starting cursor. Keep their overlap once.
  const after = latest(current) ?? 0;
  const incoming = page.messages.filter(post => post.id > after);
  return { ...page, more: current.more, catchingUp: page.more,
    messages: incoming.length ? [...current.messages, ...incoming] : current.messages };
}

function Desk({ uid, staff, admin, allowed, floating = false, paused = false, conversationId }: {
  uid: string; staff: boolean; admin: boolean; allowed: boolean; floating?: boolean; paused?: boolean; conversationId?: string;
}) {
  const t = useT(), w = feedbackText(t), trial = useTrial();
  const [batch, setBatch] = useState("");
  const [category, setCategory] = useState("");
  const [score, setScore] = useState(0);
  const labels = {
    onboarding: w("onboarding"), bug: w("bug"), suggestion: w("suggestion"),
    trading: t(...queues.trading), account: t(...queues.account), assets: t(...queues.assets), other: t(...queues.other),
  };
  const options = (Object.keys(labels) as Category[]).filter(id => trial || id in queues)
    .map(id => <option key={id} value={id}>{labels[id]}</option>);
  const cache = useQueryClient();
  const [view, setView] = useState(staff ? "open" : "all");
  const [offset, setOffset] = useState(0);
  const [params, setParams] = useSearchParams();
  const depositChat = floating || (!staff && params.get("chat") === "deposit");
  const funding = fundingText(t, false);
  const [selected, setSelected] = useState<number | "new" | undefined>(() => {
    if (!depositChat && trial && !staff && params.get("feedback") === "1") return "new";
    const id = (floating ? conversationId : params.get("ticket")) ?? "";
    return (!staff || admin) && /^[1-9]\d{0,9}$/.test(id) && Number(id) <= 2147483647 ? Number(id) : undefined;
  });
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const last = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const anchor = useRef<number>();
  const retry = useRef<{ key: string; id: string }>();
  const key = ["exchange", "portfolio", "support", uid, staff, ...(trial ? ["trial", admin] : [])];
  const listCategory = depositChat ? "assets" : category;
  const list = useQuery({
    queryKey: [...key, view, offset, listCategory, batch], refetchInterval: depositChat ? false : 8000, gcTime: 0,
    enabled: !depositChat || selected === undefined,
    retry: (count, err) => !unavailable(err) && count < 1,
    queryFn: async ({ signal }) => (await api.get<List>(base, { signal, params: {
      staff, view, offset, ...(listCategory && { category: listCategory }), ...(batch && { batch }),
    } })).data,
  });
  const threadKey = [...key, selected];
  const thread = useQuery<Thread>({
    queryKey: threadKey, enabled: typeof selected === "number", gcTime: 0,
    retry: (count, err) => !unavailable(err) && count < 1,
    refetchOnWindowFocus: !paused,
    refetchInterval: query => paused || unavailable(query.state.error) ? false :
      !query.state.error && query.state.data?.catchingUp ? 50 : 3000,
    queryFn: async ({ signal }) => {
      const current = cache.getQueryData<Thread>(threadKey);
      const params = { staff, after: latest(current) };
      const { data } = await api.get<Thread>(base + "/" + selected, { signal, params });
      return append(current, data);
    },
  });
  // A poll can lose access when another agent takes over. Never continue
  // showing a cached conversation or agent roster after a denied refresh.
  const directory = unavailable(list.error) ? undefined : list.data;
  useEffect(() => {
    if (depositChat && selected === undefined && directory) {
      setSelected(directory.items.find(item => item.title === depositChatSubject)?.id ?? "new");
    }
  }, [depositChat, selected, directory]);
  const denied = unavailable(thread.error) || (staff && unavailable(list.error));
  const ticket = denied ? undefined : thread.data;
  const { refetch: refreshList } = list;
  useEffect(() => {
    if (denied) {
      setDraft("");
      void refreshList();
    }
  }, [denied, refreshList]);
  const items = directory?.items.filter(item => !denied || item.id !== selected);
  const survey = !!trial && !staff && ticket?.state === "resolved";
  const followup = !!trial && staff && ticket?.state === "resolved";
  const rating = survey ? score : 0;
  useEffect(() => { if (!survey) setScore(0); }, [survey]);
  useLayoutEffect(() => {
    const log = last.current;
    if (!log || paused) return;
    if (anchor.current !== undefined) {
      log.scrollTop = log.scrollHeight - anchor.current;
      anchor.current = undefined;
    } else if (follow.current) log.scrollTop = log.scrollHeight;
  }, [selected, ticket?.messages.length, paused]);

  function choose(value?: number | "new") {
    if (busy) return;
    setError("");
    setDraft("");
    setSelected(value);
    setScore(0);
    follow.current = true;
    anchor.current = undefined;
    retry.current = undefined;
  }

  async function loadEarlier() {
    if (busy || !ticket?.more) return;
    setBusy(true);
    setError("");
    try {
      const params = { staff, before: ticket.messages[0].id };
      const { data } = await api.get<Thread>(base + "/" + selected, { params });
      await cache.cancelQueries({ queryKey: threadKey });
      const log = last.current;
      if (log && data.messages.length) anchor.current = log.scrollHeight - log.scrollTop;
      cache.setQueryData<Thread>(threadKey, current => current && {
        ...current, more: data.more, messages: [...data.messages, ...current.messages],
      });
    } catch (err) {
      setError(localError(err, t));
      if (unavailable(err)) void thread.refetch();
    } finally { setBusy(false); }
  }

  async function send(body: Command, target = selected) {
    if (busy || !target) return;
    const create = target === "new";
    const fingerprint = JSON.stringify([target, body]);
    if (retry.current?.key !== fingerprint) retry.current = { key: fingerprint, id: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const params = { staff, after: target === selected ? latest(ticket) : undefined };
      const { data } = await api.post<Thread>(create ? base : base + "/" + target,
        { ...body, request_id: retry.current.id }, { params, timeout: 20000 });
      retry.current = undefined;
      await cache.cancelQueries({ queryKey: [...key, data.id] });
      follow.current = true;
      cache.setQueryData<Thread>([...key, data.id], current => create || target !== selected ? data : append(current, data));
      setSelected(data.id);
      if (target !== selected || "text" in body || body.action === "rate") setDraft("");
      setScore(0);
      setOffset(0);
      if (create) {
        setView("all");
        setCategory("");
        // Refreshing a submitted trial form should show its ticket.
        if (!floating) {
          if (depositChat) setParams({ chat: "deposit", ticket: String(data.id) }, { replace: true });
          else if (trial) setParams({ ticket: String(data.id) }, { replace: true });
        }
      }
      if (!depositChat) void list.refetch();
    } catch (err) {
      setError(localError(err, t));
      if (!create && selected === target) void thread.refetch();
      if (staff) void list.refetch();
    } finally { setBusy(false); }
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (depositChat) {
      if (text) void send(selected === "new" ? { title: depositChatSubject, category: "assets", text } : { action: "reply", text });
    } else if (selected === "new") {
      const fields = new FormData(event.currentTarget);
      if (text) void send({ title: String(fields.get("title")).trim(), category: String(fields.get("category")), text });
    } else if (rating) {
      void send({ action: "rate", rating, ...(text && { text }) });
    } else if (text) void send({ action: followup ? "followup" : "reply", text });
  }

  const compose = trial ? w("feedback") : t("新建工单", "New ticket");
  const newTicket = <button className="primary" disabled={busy} onClick={() => choose("new")}>
    <IconPlus size={17} />{compose}
  </button>;
  const messages = <div className="desk-log" role="log" ref={last} onScroll={({ currentTarget: log }) => {
    follow.current = log.scrollHeight - log.scrollTop - log.clientHeight < 32;
  }}>
    {ticket?.more && <button type="button" className="outline" disabled={busy} onClick={() => void loadEarlier()}>
      {t("加载更早的消息", "Load earlier messages")}</button>}
    {ticket?.messages.map(post => <div key={post.id} className={post.staff === staff ? "outgoing" : ""}>
      <small>{post.staff ? t("客服", "Support") : t("用户", "User")} · {utc(post.time, true)} UTC</small>
      <div>{post.kind === "followup" && <strong>{w("followup")} · </strong>}
        {post.kind === "rating" && <strong>{w("rated")} {post.rating} / 5 </strong>}
        {post.text || (post.kind === "rating" ? null : post.staff
          ? t("客服更新了状态", "Support changed status") : t("用户更新了状态", "User changed status"))}
      </div>
    </div>)}
  </div>;
  if (depositChat) return <section className={floating ? "deposit-chat" : "panel deposit-chat"}
    aria-labelledby={floating ? undefined : "deposit-chat-title"}>
    {!floating && <header>
      <h1 id="deposit-chat-title"><IconHeadset aria-hidden="true" />{funding("contactDepositSupport")}</h1>
      <Link className="outline" to={pages.funding + "?service=deposit"}>{funding("backToDeposit")}</Link>
    </header>}
    <div className="desk-thread">
      {denied ? <p role="alert">{w("inaccessible")}</p> :
        selected === "new" || ticket ? messages : <Loading retry={list.isError ? list.refetch : thread.isError ? thread.refetch : undefined} />}
      {error && <p role="alert" className="down">{error}</p>}
      {thread.isError && ticket && <p className="down">{t("正在重新连接…", "Reconnecting…")}</p>}
      {denied || ticket?.state === "closed" ? <button className="outline" onClick={() => choose("new")}>
        {funding("newChat")}
      </button> : (selected === "new" || ticket) && <form className="deposit-chat-compose" onSubmit={submit}>
        <textarea aria-label={funding("chatMessage")} placeholder={funding("chatMessage")}
          rows={2} maxLength={2000} disabled={busy} value={draft} onChange={event => setDraft(event.target.value)} />
        <button className="primary" disabled={busy || !draft.trim()}><IconSend size={17} aria-hidden="true" />{t("发送", "Send")}</button>
      </form>}
    </div>
  </section>;
  return <div className="wallet support-page">
    <div className="page-top"><h1><IconHeadset />{staff ? t("客服工作台", "Support desk") : t("在线客服", "Support")}</h1>
      {allowed && <Link className="outline" to={staff ? "/support" : "/support?staff=1"}>
        {staff ? t("我的工单", "My tickets") : t("客服工作台", "Support desk")}</Link>}
    </div>
    <p>{trial ? w(staff && !admin ? "scope" : "security") : t("站内会话由本机管理员回复。请勿发送密码、验证码或恢复码。",
      "Local operators reply here. Never send passwords, verification codes or recovery codes.")}</p>
    {error && <p className="down" role="alert">{error}</p>}
    <div className={"panel support-layout" + (selected ? " selected" : "")}>
      <aside>
        <div className="desk-tools">
          <select disabled={busy} value={view} aria-label={t("筛选工单", "Filter tickets")}
            onChange={e => { setView(e.target.value); setOffset(0); choose(); }}>
            <option value="all">{t("全部工单", "All tickets")}</option>
            <option value="open">{t(...states.open)}</option>
            <option value="done">{t("已处理", "Done")}</option>
            {staff && <option value="mine">{t("我接手的", "Assigned to me")}</option>}
          </select>
          {!staff && newTicket}
          {trial && <select aria-label={w("filter")} disabled={busy} value={category}
            onChange={event => { setCategory(event.target.value); setOffset(0); choose(); }}>
            <option value="">{w("categories")}</option>{options}
          </select>}
          {trial && staff && <select aria-label={w("batch")} value={batch} disabled={busy}
            onChange={event => { setBatch(event.target.value); setOffset(0); choose(); }}>
            <option value="">{w("batches")}</option>
            {Array.from(new Set([...(directory?.batches ?? []), batch])).filter(Boolean).map(value =>
              <option key={value} value={value}>{value}</option>)}
          </select>}
        </div>
        {!items ? <Loading retry={list.isError ? () => void list.refetch() : undefined} /> :
          !items.length ? <p className="empty">{t("暂无工单", "No tickets")}</p> :
          items.map(item => {
            const claim = trial && staff && !admin && !item.assigned;
            return <button className="ticket-row" key={item.id} aria-pressed={selected === item.id}
              disabled={busy || (claim && item.state === "closed")} onClick={() =>
                claim ? void send({ action: "assign" }, item.id) : choose(item.id)}>
              <small>#{item.id} · {labels[item.category]}<span>{t(...states[item.state])}</span></small>
              <b>{claim ? item.state === "closed" ? t("待接单", "Unassigned") : w("claim") : item.title}</b>
              {trial && item.batch && <small>{w("batch")} · {item.batch}</small>}
              <small>{utc(item.updated, true)} UTC{item.overdue && <strong className="down">{w("late")}</strong>}</small>
            </button>;
          })}
        {(offset > 0 || directory?.more) && <div className="desk-tools">
          <button disabled={!offset || busy} onClick={() => setOffset(offset - 20)}>{t("上一页", "Previous")}</button>
          <button disabled={!directory?.more || busy} onClick={() => setOffset(offset + 20)}>{t("下一页", "Next")}</button>
        </div>}
      </aside>
      <section className="desk-thread">
        <button className="desk-back" disabled={busy} onClick={() => choose()}>
          <IconChevronLeft size={16}/>{t("工单列表", "Tickets")}</button>
        {selected === "new" ? <form className="new-ticket" onSubmit={submit}>
          <h2>{compose}</h2>
          <label>{t("问题分类", "Category")}<select name="category" disabled={busy}>
            {options}
          </select></label>
          <label>{t("工单标题", "Subject")}<input maxLength={100} disabled={busy} name="title" required pattern=".*\S.*" /></label>
          <label>{t("问题描述", "Description")}<textarea rows={6} required maxLength={2000} disabled={busy}
            placeholder={trial ? w("description") : undefined} value={draft} onChange={e => setDraft(e.target.value)} /></label>
          <button disabled={busy || !draft.trim()} className="primary">{t("提交工单", "Submit ticket")}</button>
        </form> : !selected ? <div className="desk-placeholder"><IconMessageCircle size={40} />
          <b>{t("选择工单查看会话", "Select a conversation")}</b>
          <small>{t("新回复将在对话中自动显示。", "Replies appear automatically.")}</small>
        </div> : denied ? <p role="alert">{w("inaccessible")}</p> : !ticket ? <Loading retry={thread.isError ? () => void thread.refetch() : undefined} /> : <>
          <div className="desk-subject"><h2>#{ticket.id} · {ticket.title}</h2>
            <small>{labels[ticket.category]} · {t(...states[ticket.state])} · {ticket.mine
              ? t("我接手的", "Assigned to me") : ticket.assigned ? t("已接单", "Assigned") : t("待接单", "Unassigned")}</small>
            {ticket.overdue && <strong className="down">{w("late")}</strong>}
            {trial && <FeedbackTimeline data={ticket} />}
            {staff && admin && ticket.category === "assets" && ticket.title === depositChatSubject &&
              <Link className="outline" to={pages.adminRealFunding + "?ticket=" + ticket.id}>{realFundingText(t)("begin")}</Link>}
          </div>
          {trial && staff && admin && ticket.state !== "closed" && <AssignmentControls
            key={ticket.id + "/" + ticket.assignee_id} agents={directory?.agents ?? []} owner={ticket.assignee_id}
            assigned={ticket.assigned} busy={busy} send={send} />}
          {messages}
          {thread.isError && <p className="down">{t("正在重新连接…", "Reconnecting…")}</p>}
          <form onSubmit={submit}>
            {survey && <Survey busy={busy} score={score} setScore={setScore} />}
            {ticket.state !== "closed" && <textarea aria-label={rating ? w("comment") : t("回复内容", "Reply")} rows={3}
              placeholder={rating ? w("comment") : followup ? w("resolvedNote") : t("输入回复…", "Write a reply…")} maxLength={2000} disabled={busy}
              value={draft} onChange={e => setDraft(e.target.value)} />}
            <div className="desk-actions">
              {staff && !ticket.mine && ticket.state !== "closed" && <button className="outline" type="button"
                disabled={busy} onClick={() => void send({ action: "assign" })}>{t("接单", "Assign to me")}</button>}
              {ticket.state !== "open" && !rating && <button className="outline" type="button"
                disabled={busy} onClick={() => void send({ action: "reopen" })}>{t("重开工单", "Reopen")}</button>}
              {ticket.state !== "closed" && <>
                {!rating && <button className="outline" type="button" disabled={busy || !!draft.trim()}
                  onClick={() => void send({ action: "close" })}>{t("关闭工单", "Close ticket")}</button>}
                {staff && ticket.state === "open" && <button className="outline" type="button" disabled={busy || !draft.trim()}
                  onClick={() => void send({ action: "resolve", text: draft.trim() })}>{t("回复并解决", "Reply & resolve")}</button>}
                <button className="primary" disabled={busy || (!rating && !draft.trim())}><IconSend size={16}/>
                  {rating ? w("rate") : followup ? w("followupSend") : t("发送", "Send")}</button>
              </>}
            </div>
          </form>
        </>}
      </section>
    </div>
    <small>django-helpdesk · <a href="https://github.com/django-helpdesk/django-helpdesk" target="_blank" rel="noreferrer">BSD-3-Clause</a></small>
  </div>;
}

function SupportDesk({ uid, admin }: { uid: string; admin: boolean }) {
  const portal = usePortal(uid);
  const allowed = admin || portal.permissions.includes("support");
  const [params] = useSearchParams();
  const staff = params.get("staff") === "1";
  if (staff && !admin && !portal.data) return <Loading retry={portal.retry} />;
  return <Desk key={uid + params.toString() + String(staff && allowed)} uid={uid} admin={admin} allowed={allowed}
    staff={staff && allowed} />;
}

export default function Support() {
  return <ModeRoute><Protected>{({ user }) => <SupportDesk uid={user.id} admin={!!user.is_admin} />}</Protected></ModeRoute>;
}

export function FloatingDepositConversation({ paused, conversationId }: { paused: boolean; conversationId?: string }) {
  return <Protected>{({ user }) => <Desk key={user.id} uid={user.id} admin={!!user.is_admin}
    floating paused={paused} staff={false} allowed={false} conversationId={conversationId} />}</Protected>;
}
