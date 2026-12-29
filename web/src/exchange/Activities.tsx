import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import { IconAward, IconCopy, IconFlag, IconGift, IconTrophy, IconUsers } from "@tabler/icons-react";
import { api } from "../api/client";
import { amount, signed, tone, utc } from "./format";
import { localError, useT } from "./language";
import { useTrial } from "./TrialProvider";
import { portalKey, usePortal, type Publication } from "./portal";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";
import "./activities.css";
import "./governance.css";

interface Membership {
  code: string; invited: number; active: number; earned: string; claimed: string; available: string; rate: string;
  days: number; tasks: { id: string; goal: number; reward: string; claimed: boolean; available: boolean }[];
}
interface Player { nickname: string; score: string | null; exits: number; rank: number | null; mine: boolean }
interface Board { week: number; end: number; participants: number; leaders: Player[]; mine: Player | null }
const base = "/exchange/community";
const keys = (uid: string) => ["exchange", "portfolio", "community", uid];

function Contest({ uid, enrollment }: { uid: string; enrollment: boolean }) {
  const t = useT();
  const [previous, setPrevious] = useState(false);
  const result = useQuery({
    queryKey: [...keys(uid), "contest", previous], refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<Board>(base + "/contest", { params: { previous }, signal })).data,
  });
  const enroll = useSessionMutation({
    mutationFn: (week: number) => api.post(base + "/contest", { week }),
    onSettled: () => void result.refetch(),
  });
  const board = result.data;
  const mine = board?.mine;
  return <section className="panel contest">
    <div className="page-top">
      <h2><IconTrophy />{t("永续合约周赛", "Weekly perpetuals contest")}</h2>
      <div className="season-switch">
        <button disabled={enroll.isPending} aria-pressed={!previous} onClick={() => setPrevious(false)}>{t("本周", "This week")}</button>
        <button disabled={enroll.isPending} aria-pressed={previous} onClick={() => setPrevious(true)}>{t("上周", "Last week")}</button>
      </div>
    </div>
    {!board ? <Loading retry={result.isError ? () => void result.refetch() : undefined} /> : <>
      <p>{utc(board.week, true).slice(0, 10)} – {utc(board.end - 1, true).slice(0, 10)} UTC
        {" · "}{t("参赛人数", "Participants")} <b>{board.participants}</b></p>
      <div className="contest-entry">
        <div>
          <b>{mine ? t("我的参赛编号", "My contest ID") + " · " + mine.nickname :
            previous ? t("上周未参赛", "You did not enter last week") : t("报名后以随机编号上榜", "Join with a random contest ID")}</b>
          <p>{t("仅计报名后在当周开仓并结算的永续合约。得分为已实现净损益除以对应的平仓保证金总额。",
            "Only perpetuals opened and settled after entry within the week count. Score is net realized P&L divided by the margin released on those exits.")}</p>
        </div>
        {mine ? <strong className="my-rank">{mine.rank ? "#" + mine.rank + " · " + signed(mine.score!, 4) + "%"
          : t("暂无排名", "Unranked")}</strong> :
          !previous && <button className="primary" disabled={!enrollment || enroll.isPending} onClick={() => enroll.mutate(board.week)}>
            <IconFlag size={16}/>{t("报名参赛", "Enter contest")}</button>}
      </div>
      {enroll.isError && !previous && <p className="down" role="alert">{localError(enroll.error, t)}</p>}
      <h3>{t("模拟排行榜", "Practice leaderboard")} · Top 30</h3>
      <Table columns={[t("排名", "Rank"), t("参赛编号", "Contest ID"), t("结算笔数", "Exits"), t("得分", "Score")]}
        rows={board.leaders.map(player => ({ key: player.nickname, cells: [
          <b>#{player.rank}</b>, <span className={player.mine ? "my-rank" : ""}>{player.nickname}{player.mine ? " · " + t("我", "Me") : ""}</span>,
          player.exits, <b className={tone(player.score!)}>{signed(player.score!, 4)}%</b>,
        ] }))} />
    </>}
  </section>;
}

function Rewards({ invites, uid, claims }: { invites: boolean; uid: string; claims: boolean }) {
  const t = useT();
  const cache = useQueryClient();
  const [copy, setCopy] = useState("");
  const status = useQuery({
    queryKey: [...keys(uid), "rewards"], refetchInterval: 15000,
    queryFn: async ({ signal }) => (await api.get<Membership>(base, { signal })).data,
  });
  const claim = useSessionMutation({
    mutationFn: async (reward: string) => (await api.post<{ execution: { funding_change: string } }>(
      base + "/claim", { reward, request_id: crypto.randomUUID() }, { timeout: 15000 })).data,
    onSettled: () => cache.invalidateQueries({ queryKey: ["exchange", "portfolio"] }),
  });
  const data = status.data;
  if (!data) return <Loading retry={status.isError ? () => void status.refetch() : undefined} />;
  const link = location.origin + "/register?ref=" + data.code;
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(link);
      setCopy(t("已复制", "Copied"));
    } catch { setCopy(t("请手动复制链接", "Copy the link manually")); }
  }
  return <>
    {invites ? <section className="panel invite">
      <div className="invite-overview">
        <h2><IconUsers />{t("我的邀请码", "My invitation code")}</h2>
        <strong className="invite-code">{data.code}</strong>
        <p>{t("好友注册时填写邀请码。好友成交后，你可领取其实际模拟手续费的",
          "When a friend registers with your code, you can claim this share of their simulated trading fees")} {Number(data.rate) * 100}%</p>
        <div className="invite-address">
          <input readOnly value={link} aria-label={t("邀请链接", "Invitation link")} onFocus={e => e.target.select()} />
          <button className="outline" onClick={copyLink}><IconCopy size={16}/>{t("复制链接", "Copy link")}</button>
        </div>
        <p role="status">{copy || t("链接仅适用于当前本机实例，也可以直接分享邀请码。",
          "This link works on this local instance only. You can also share the code.")}</p>
      </div>
      <div className="invite-stats">
        <dl>
          <div><dt>{t("已邀请", "Invited")}</dt><dd>{data.invited}</dd></div>
          <div><dt>{t("产生手续费", "Paid fees")}</dt><dd>{data.active}</dd></div>
          <div><dt>{t("累计返佣", "Total rebates")}</dt><dd>{amount(data.earned)}</dd></div>
          <div><dt>{t("已领取", "Claimed")}</dt><dd>{amount(data.claimed)}</dd></div>
        </dl>
        <div className="rebate"><div><small>{t("可领取", "Available")} · USDT</small>
          <b>{amount(data.available)}</b></div>
          <button className="primary" disabled={!claims || claim.isPending || Number(data.available) <= 0}
            onClick={() => claim.mutate("referral")}>{t("领取返佣", "Claim rebate")}</button>
        </div>
      </div>
    </section> : <div className="task-list">
      {data.tasks.map(task => <section className="panel milestone" key={task.id}>
        <h2>{task.id === "first_fill" ? <IconGift /> : <IconAward />}
          {task.id === "first_fill" ? t("首笔成交奖励", "First fill bonus") : t("三日交易奖励", "Three-day bonus")}</h2>
        <p>{task.id === "first_fill" ? t("完成首笔模拟成交", "Complete your first fill") :
          t("累计 3 个 UTC 日期有成交", "Trade on three distinct UTC days")}</p>
        <div><b>+{amount(task.reward)} USDT</b>
          <button className={task.available ? "primary" : "outline"} disabled={!claims || !task.available || claim.isPending}
            onClick={() => claim.mutate(task.id)}>{task.claimed ? t("已领取", "Claimed") :
              task.available ? t("领取奖励", "Claim bonus") : Math.min(data.days, task.goal) + " / " + task.goal}</button>
        </div>
        <progress aria-label={task.id === "first_fill" ? t("首笔成交奖励", "First fill bonus") : t("三日交易奖励", "Three-day bonus")}
          max={task.goal} value={Math.min(data.days, task.goal)} />
      </section>)}
    </div>}
    {claim.isError && <p role="alert" className="down">{localError(claim.error, t)}</p>}
    {claim.data && <p role="status" className="up">{t("已存入资金账户", "Added to funding")} +{amount(claim.data.execution.funding_change)} USDT</p>}
    <div className="activity-note">
      <small>{t("模拟奖励无现金价值，不计入交易损益。每个任务仅限领取一次。", "Rewards have no cash value and do not affect trading P&L. Each milestone pays once.")}</small>
      <Link to="/wallet?tab=history&section=assets">{t("资金流水", "Ledger")} →</Link>
    </div>
  </>;
}

function EventEntry({ uid, item }: { uid: string; item: Publication }) {
  const t = useT();
  const cache = useQueryClient();
  const [requestId] = useState(() => crypto.randomUUID());
  const join = useSessionMutation({
    mutationFn: async () => api.post(base + "/activities/" + item.id + "/join",
      { request_id: requestId, revision: item.revision }, { timeout: 10000 }),
    onSettled: () => cache.invalidateQueries({ queryKey: portalKey(uid) }),
  });
  return <article className="gov-row">
    <div>
      <h3>{item.title}</h3>
      <small>{utc(item.start, true)} – {utc(item.end, true)} UTC · {t("报名人数", "Sign-ups")} {item.participants}</small>
      <p>{item.body}</p>
      {join.isError && !item.joined && <p className="down" role="alert">{localError(join.error, t)}</p>}
    </div>
    <button className={item.joined ? "outline" : "primary"} disabled={join.isPending || item.joined}
      onClick={() => join.mutate()}>{item.joined ? t("已报名", "Joined") : t("报名活动", "Join event")}</button>
  </article>;
}

function Published({ uid, kind, first, cursor }: {
  uid: string; kind: Publication["kind"]; first: Publication[]; cursor: number | null;
}) {
  const t = useT();
  const [pages, setPages] = useState<number[]>([]);
  const before = pages.at(-1);
  const page = useQuery({
    queryKey: [...portalKey(uid), kind, before], enabled: !!before, gcTime: 0, retry: false, refetchInterval: 30000,
    queryFn: async ({ signal }) => (await api.get<{ items: Publication[]; before: number | null }>(
      base + "/content", { params: { kind, before }, signal, timeout: 10000 })).data,
  });
  const data = before ? page.isError ? undefined : page.data : { items: first, before: cursor };
  if (!first.length && !before) return null;
  const events = kind === "activity";
  return <section className="panel gov-published">
    <h2>{events ? t("限时活动", "Current events") : t("平台公告", "Announcements")}</h2>
    {events && <p>{t("报名仅记录参与，不会自动发放奖励或交易。", "Joining records participation only. It creates no rewards or trades.")}</p>}
    {!data ? <Loading retry={page.isError ? () => void page.refetch() : undefined} />
      : !data.items.length ? <p className="empty">{t("暂无记录", "No records yet")}</p>
      : data.items.map(item => events
        ? <EventEntry key={item.id + "-" + item.revision} item={item} uid={uid} />
        : <details key={item.id}>
          <summary>{item.title}</summary>
          <small>{utc(item.start, true)} – {utc(item.end, true)} UTC</small>
          <p>{item.body}</p>
        </details>)}
    {(!!before || !!data?.before) && <div className="gov-nav">
      {!!before && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>{t("上一页", "Previous")}</button>}
      {!!data?.before && <button className="outline" onClick={() => setPages([...pages, data.before!])}>{t("下一页", "Next")}</button>}
    </div>}
  </section>;
}

function Program({ uid, invites }: { uid: string; invites: boolean }) {
  const t = useT();
  const { data, retry } = usePortal(uid);
  if (!data) return <Loading retry={retry} />;
  const { announcements, activities, settings } = data;
  return <>
    {!invites && <>
      <Published uid={uid} kind="announcement" first={announcements} cursor={data.announcements_before} />
      <Published uid={uid} kind="activity" first={activities} cursor={data.activities_before} />
    </>}
    {!settings.claims_open && <p role="status">{t("奖励和返佣领取已暂停。", "Bonus and rebate claims are paused.")}</p>}
    <Rewards uid={uid} invites={invites} claims={settings.claims_open} />
    {!invites && !settings.enrollment_open && <p role="status">{t("周赛报名已暂停。", "Contest entry is paused.")}</p>}
    {!invites && <Contest uid={uid} enrollment={settings.enrollment_open} />}
  </>;
}

export default function Activities({ invites = false }: { invites?: boolean }) {
  const t = useT();
  const local = useTrial() === false;
  const title = t("活动中心", "Activities");
  const invite = t("邀请返佣", "Invitations");
  return <Protected>{({ user }) => <div className="wallet activities">
    <div className="page-top"><h1>{invites ? invite : title}</h1>
      {local && <Link className="outline" to={invites ? "/activities" : "/invitations"}>{invites ? title : invite} →</Link>}
    </div>
    <Program key={user.id + String(invites)} uid={user.id} invites={invites} />
  </div>}</Protected>;
}
