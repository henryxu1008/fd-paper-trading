import { usePortal } from "./portal";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  IconArrowUpRight, IconBookmark, IconBookmarkFilled, IconChartLine, IconEdit, IconFlag,
  IconMessageCircle, IconMessages, IconRefresh, IconTrophy, IconTrash,
} from "@tabler/icons-react";
import { Community, rankTraders, useTraderBoard, type Listing } from "./Community";
import { CopySetup } from "./CopyPlans";
import { useExchange } from "./data";
import { fmt, signed, tone, utc } from "./format";
import { useT } from "./language";
import { Composer, ReviewDialog } from "./SocialForms";
import {
  socialError, useSocialPage, useSocialQuery, useSocialWrite, type Comment, type Post, type Profile, type Report,
} from "./socialData";
import { strategySummary } from "./strategyLabels";
import type { Portfolio } from "./types";
import { AssetIcon, Loading } from "./ui";
import { Protected } from "./Wallet";
import "./leaders.css";
import "./social.css";

const profileUrl = (alias: string) => "/social?trader=" + encodeURIComponent(alias);
const days = "30";

function Avatar({ name }: { name: string }) {
  return <span className="social-avatar" aria-hidden="true">{name.slice(-2)}</span>;
}

function Byline({ item }: { item: Comment }) {
  const t = useT();
  return <div className="social-byline">
    <Link to={profileUrl(item.author)}><Avatar name={item.author} />{item.author}</Link>
    {item.mine && <small>{t("我", "Me")}</small>}
    <time dateTime={new Date(item.created_at * 1000).toISOString()}>{utc(item.created_at, true).slice(0, 16)} UTC</time>
  </div>;
}

function Pager({ page, previous, next }: { page: number; previous?: () => void; next?: () => void }) {
  const t = useT();
  if (!previous && !next) return null;
  return <div className="social-pager">
    <button className="outline" disabled={!previous} onClick={previous}>{t("上一页", "Previous")}</button>
    <span>{page}</span>
    <button className="outline" disabled={!next} onClick={next}>{t("下一页", "Next")}</button>
  </div>;
}

function Strategy({ trader }: { trader: Listing }) {
  const { snapshot, portfolio } = useExchange();
  const market = snapshot?.markets.find(m => m.symbol === trader.symbol);
  const active = portfolio?.copies?.some(p => p.publication_id === trader.id);
  const [copy, setCopy] = useState(false);
  const stats = trader.performance;
  const t = useT();
  return <div className="social-strategy">
    <div className="social-line">
      {market ? <AssetIcon market={market} size={28} /> : <IconChartLine />}
      <div><b>{trader.alias} · {trader.symbol}</b><p>{strategySummary(trader.template, trader.params, t)}</p></div>
      {trader.mine ? <Link className="outline" to="/strategies?tab=mine">{t("我的策略", "My strategies")}</Link>
        : <button className="outline" disabled={active || !market?.open} onClick={() => setCopy(true)}>
          {active ? t("已启用", "Enabled") : t("自动跟单", "Auto copy")}</button>}
    </div>
    {stats ? <dl>
      <div><dt>{t("30 天已实现回报率", "30d realized return")}</dt>
        <dd className={tone(stats.realized_pct ?? 0)}>{stats.realized_pct == null ? "—" : signed(stats.realized_pct) + "%"}</dd></div>
      <div><dt>{t("胜率", "Win rate")}</dt><dd>{stats.exits ? fmt(100 * stats.wins / stats.exits, 1) + "%" : "—"}</dd></div>
      <div><dt>{t("成交 / 卖出", "Fills / sells")}</dt><dd>{stats.fills} / {stats.exits}</dd></div>
    </dl> : <p>{t("未公开绩效", "Performance not shared")}</p>}
    {copy && <CopySetup origin="trader" id={trader.id} alias={trader.alias} symbol={trader.symbol}
      holding={trader.holding} close={() => setCopy(false)} />}
  </div>;
}

function ContentAction({ owner, item }: { owner: string; item: Comment }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const action = item.mine ? "withdraw" : "report";
  return <>
    <button className="social-moderate" disabled={!item.mine && item.reported} onClick={() => setOpen(true)}>
      {item.mine ? <><IconTrash size={16} />{t("撤回", "Withdraw")}</>
        : <><IconFlag size={16} />{item.reported ? t("已举报", "Reported") : t("举报", "Report")}</>}
    </button>
    {open && <ReviewDialog task={{ item, action }} owner={owner} close={() => setOpen(false)} />}
  </>;
}

interface PostProps { owner: string; me: string; post: Post }
function Replies({ owner, me, post }: PostProps) {
  const t = useT();
  const [replying, setReplying] = useState(false);
  const pager = useSocialPage<Comment>(owner, "/posts/" + post.id + "/comments");
  const { data, isError, error, refetch } = pager.query;
  return <div className="social-thread">
    <button className="outline" disabled={isError || !data} onClick={() => setReplying(true)}>
      <IconEdit size={16} />{t("写评论", "Write a comment")}
    </button>
    {isError ? <p role="alert"><button onClick={() => void refetch()}><IconRefresh size={16} />{socialError(error, t)}</button></p>
      : !data ? <Loading /> : <>
        {!data.items.length && <p>{t("暂无评论", "No comments yet")}</p>}
        {data.items.map(item => <article key={item.id}>
          <Byline item={item} /><p className="social-body">{item.text}</p>
          <ContentAction owner={owner} item={item} />
        </article>)}
        <Pager {...pager} />
      </>}
    {replying && <Composer me={me} owner={owner} draft={{ post: post.id }} close={() => setReplying(false)}
      submitted={() => { setReplying(false); pager.first(); }} />}
  </div>;
}

function Entry({ owner, me, post }: PostProps) {
  const t = useT();
  const [expanded, setExpanded] = useState(false);
  const { busy, write, error } = useSocialWrite(owner);
  return <article className="panel social-post">
    <Byline item={post} />
    <p className="social-body">{post.text}</p>
    {post.trader && <Strategy trader={post.trader} />}
    <div className="social-actions">
      <button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <IconMessageCircle size={18} />{t("评论", "Comments")} {post.comments}
      </button>
      <button aria-pressed={post.saved} disabled={busy}
        onClick={() => void write("/posts/" + post.id + "/save", { saved: !post.saved })}>
        {post.saved ? <><IconBookmarkFilled size={18} />{t("已收藏", "Saved")}</>
          : <><IconBookmark size={18} />{t("收藏", "Save")}</>}
      </button>
      <ContentAction owner={owner} item={post} />
    </div>
    {error && <p role="alert" className="down">{error}</p>}
    {expanded && <Replies post={post} owner={owner} me={me} />}
  </article>;
}

function ProfileCard({ owner, author }: { owner: string; author: string }) {
  const t = useT();
  const { data, isError, error, refetch } = useSocialQuery<Profile>(owner, "/profile/" + encodeURIComponent(author), { days });
  if (isError) return <p role="alert"><button onClick={() => void refetch()}><IconRefresh size={16} />{socialError(error, t)}</button></p>;
  if (!data) return <Loading />;
  return <section className="panel social-profile">
    <div className="social-line"><Avatar name={data.author} /><h2>{data.author}</h2></div>
    <dl>
      <div><dt>{t("动态", "Posts")}</dt><dd>{data.posts}</dd></div>
      <div><dt>{t("评论", "Comments")}</dt><dd>{data.comments}</dd></div>
      <div><dt>{t("公开策略", "Public strategies")}</dt><dd>{data.traders.length}</dd></div>
    </dl>
    {data.traders.map(trader => <Strategy key={trader.id} trader={trader} />)}
    {!data.traders.length && <p>{t("还没有在动态中分享公开策略。", "No public strategies shared in posts yet.")}</p>}
  </section>;
}

function Highlights({ owner }: { owner: string }) {
  const t = useT();
  const board = useTraderBoard(owner, days);
  const leaders = rankTraders(board.data?.items ?? [], "return").filter(row => row.performance?.realized_pct != null).slice(0, 5);
  return <section className="panel social-highlights">
    <h2><IconTrophy size={20} />{t("绩效排行", "Performance")}</h2>
    <p>{t("30 天已实现回报率", "30d realized return")}</p>
    {board.isError ? <Loading retry={() => void board.refetch()} /> : !board.data ? <Loading />
      : !leaders.length ? <p className="social-blank">{t("公开策略产生卖出记录后才会显示回报率。",
        "Returns appear once a public strategy records a sale.")}</p>
      : leaders.map((item, index) => <Link key={item.id} className="social-line"
        to={item.social_author ? profileUrl(item.social_author) : "/social?tab=ranking"}>
        <b>#{index + 1}</b><div>{item.alias}<p>{item.symbol}</p></div>
        <strong className={tone(item.performance!.realized_pct!)}>{signed(item.performance!.realized_pct!) + "%"}</strong>
      </Link>)}
    <Link className="text-action" to="/social?tab=ranking">{t("查看完整排行", "Full leaderboard")}<IconArrowUpRight size={15} /></Link>
  </section>;
}

function Feed({ wallet, view, author, strategy }: {
  wallet: Portfolio; view: string; author?: string; strategy: string | null;
}) {
  const t = useT();
  const [, setParams] = useSearchParams();
  const owner = wallet.user.id;
  const pager = useSocialPage<Post, { me: string }>(owner, "/posts", { view, author, days });
  const { data, isFetching, isError, error, refetch } = pager.query;
  const [posting, setPosting] = useState(false);
  return <div className="social-columns">
    <div className="social-list">
      {author && <ProfileCard owner={owner} author={author} />}
      <div className="social-line social-toolbar">
        {author ? <h2>{t("近期动态", "Recent posts")}</h2> :
          data && <Link to={profileUrl(data.me)}><Avatar name={data.me} />{data.me}<IconArrowUpRight size={15} /></Link>}
        <button className="icon-button" aria-label={t("刷新", "Refresh")} disabled={isFetching} onClick={() => void refetch()}>
          <IconRefresh size={17} /></button>
        {!author && <button className="primary" disabled={!data || isError} onClick={() => setPosting(true)}>
          <IconEdit size={17} />{t("发动态", "New post")}</button>}
      </div>
      {isError ? <p role="alert" className="down">{socialError(error, t)}</p> : !data ? <Loading /> : <>
        {!data.items.length && <div className="panel social-empty">
          {view === "saved" ? <IconBookmark size={35} /> : <IconMessages size={35} />}
          <h2>{view === "saved" ? t("暂无收藏", "No saved posts") : t("暂无动态", "No posts yet")}</h2>
          <p>{view === "saved" ? t("在动态下方点收藏，稍后从这里查看。", "Save a post to read it here later.")
            : author ? t("该交易员还没有可见的动态。", "No posts are visible for this trader.")
            : t("分享模拟交易心得，或为已公开的策略配上交易思路。",
              "Discuss practice trades or explain a strategy you have published.")}</p>
        </div>}
        {data.items.map(post => <Entry owner={owner} me={data.me} post={post} key={post.id} />)}
        <Pager {...pager} />
      </>}
      {data && (posting || strategy !== null) && <Composer me={data.me} owner={owner}
        draft={{ plans: wallet.copies ?? [], publication: strategy ?? "" }}
        close={() => { setPosting(false); if (strategy !== null) setParams({}, { replace: true }); }}
        submitted={() => { setPosting(false); pager.first(); setParams({ tab: "mine" }, { replace: true }); }} />}
    </div>
    <aside>
      <Highlights owner={owner} />
      <section className="panel social-notes">
        <h2>{t("社区说明", "About this community")}</h2>
        <p>{t("动态与评论仅同一模拟盘的登录用户可见。收藏仅自己可见。点击社区身份可查看主页。",
          "Posts and comments are shared with signed-in users of this venue. Bookmarks are private. Select a community name to open a profile.")}</p>
        <p>{t("仅统计本次公开期间的模拟成交。已实现回报率为卖出净损益除以对应成本，胜率按卖出笔数计算。无样本或未公开的指标排在末尾。",
          "Only simulated fills during this listing count. Return is net realized P&L divided by sold cost basis. Win rate counts sales. Missing metrics rank last.")}</p>
        <Link className="text-action" to="/strategies?tab=mine">{t("我的策略", "My strategies")}<IconArrowUpRight size={15} /></Link>
      </section>
    </aside>
  </div>;
}

function ReportList({ owner, view }: { owner: string; view: string }) {
  const t = useT();
  const pager = useSocialPage<Report>(owner, "/reports", { view });
  const { data, isError, refetch } = pager.query;
  const [review, setReview] = useState<{ item: Report; action: "hide" | "dismiss" }>();
  if (isError || !data) return <Loading retry={isError ? () => void refetch() : undefined} />;
  return <div className="social-list">
    {!data.items.length && <p className="social-empty">{t("暂无举报", "No reports")}</p>}
    {data.items.map(row => <article key={row.id} className="panel social-report">
      <div className="social-line"><b>#{row.id} · {row.kind === "post" ? t("动态", "Post") : t("评论", "Comment")}</b>
        <span>{row.author}</span><time>{utc(row.created_at, true)} UTC</time></div>
      <p className="social-body">{row.text}</p>
      <p>{t("举报原因", "Report reason")} · {row.reason}</p>
      {row.status === "open" ? <div className="social-line">
        <button className="outline" onClick={() => setReview({ item: row, action: "dismiss" })}>{t("驳回举报", "Dismiss report")}</button>
        <button className="primary" onClick={() => setReview({ item: row, action: "hide" })}>{t("隐藏内容", "Hide content")}</button>
      </div> : <>
        <b>{row.status === "hidden" ? t("已隐藏", "Hidden") : t("已驳回", "Dismissed")}</b>
        {row.decided_at && <time>{utc(row.decided_at, true)} UTC</time>}
        <p>{t("处理原因", "Decision reason")} · {row.decision}</p>
      </>}
    </article>)}
    <Pager {...pager} />
    {review && <ReviewDialog task={review} close={() => setReview(undefined)} owner={owner} />}
  </div>;
}

function Reports({ owner }: { owner: string }) {
  const t = useT();
  const [closed, setClosed] = useState(false);
  const view = closed ? "closed" : "open";
  return <div className="social-reports">
    <div className="money-switch">
      <button aria-pressed={!closed} onClick={() => setClosed(false)}>{t("待处理", "Pending")}</button>
      <button aria-pressed={closed} onClick={() => setClosed(true)}>{t("已处理", "Reviewed")}</button>
    </div>
    <ReportList owner={owner} key={view} view={view} />
  </div>;
}

function Center({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const { permissions } = usePortal(wallet.user.id);
  const tabs = {
    all: t("最新动态", "Latest"), saved: t("我的收藏", "Saved"), mine: t("我的动态", "My posts"),
    ranking: t("绩效排行", "Performance"),
    ...((wallet.user.is_admin || permissions.includes("moderation")) && { reports: t("社区举报", "Reports") }),
  };
  const requested = params.get("tab") ?? "";
  const author = params.get("trader") || undefined;
  const view = !author && Object.hasOwn(tabs, requested) ? requested : "all";
  return <section className="demo-leaders social-center">
    <div className="page-top">
      <h1>{author ? t("交易员主页", "Trader profile") : t("交易社区", "Trading community")}</h1>
      {author ? <Link className="outline" to="/social">{t("返回社区", "Back to community")}</Link>
        : <Link className="outline" to="/strategies?tab=mine">{t("策略中心", "Strategies")}<IconArrowUpRight size={16} /></Link>}
    </div>
    {!author && <div className="category-tabs">{Object.entries(tabs).map(([key, label]) =>
      <button key={key} aria-pressed={view === key} onClick={() => setParams(key === "all" ? {} : { tab: key })}>{label}</button>)}</div>}
    {view === "reports" ? <Reports owner={wallet.user.id} />
      : view === "ranking" ? <Community owner={wallet.user.id} plans={wallet.copies?.filter(p => p.origin === "trader") ?? []} />
      : <Feed key={author || view} wallet={wallet} view={view} author={author} strategy={params.get("strategy")} />}
  </section>;
}

export function Social() {
  return <Protected>{wallet => <Center key={wallet.user.id} wallet={wallet} />}</Protected>;
}
