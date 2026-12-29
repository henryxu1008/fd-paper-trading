import { useState } from "react";
import { utc } from "./format";
import { useT } from "./language";
import { ReviewDialog, type Task } from "./SocialForms";
import { policies, useSocialPage, type Appeal, type MyReport, type Report } from "./socialData";
import { Loading } from "./ui";

export function Pager({ page, previous, next }: { page: number; previous?: () => void; next?: () => void }) {
  const t = useT();
  if (!previous && !next) return null;
  return <div className="social-pager">
    <button className="outline" disabled={!previous} onClick={previous}>{t("上一页", "Previous")}</button>
    <span>{page}</span>
    <button className="outline" disabled={!next} onClick={next}>{t("下一页", "Next")}</button>
  </div>;
}

function ReportCard({ row, act }: { row: MyReport | Report; act: (task: Task) => void }) {
  const t = useT();
  const staff = "author" in row;
  return <article className="panel social-report">
    <div className="social-line">
      <b>#{row.id} · {row.kind === "post" ? t("动态", "Post") : t("评论", "Comment")} #{row.item_id}</b>
      {staff && <span>{row.author}</span>}<time>{utc(row.created_at, true)} UTC</time>
    </div>
    {staff && <p className="social-body">{row.text}</p>}
    <p>{t("举报原因", "Report reason")} · {row.reason}</p>
    {row.status === "open" ? staff ? <div className="social-line">
      <button className="outline" onClick={() => act({ item: row, action: "dismiss" })}>{t("驳回举报", "Dismiss report")}</button>
      <button className="primary" onClick={() => act({ item: row, action: "hide" })}>{t("隐藏内容", "Hide content")}</button>
    </div> : <p>{t("待处理", "Pending")}</p>
      : <>
        <div className="social-line">
          <b>{t("初审结果", "Original decision")} · {row.status === "hidden" ? t("已隐藏", "Hidden") : t("已驳回", "Dismissed")}</b>
          {row.decided_at && <time>{utc(row.decided_at, true)} UTC</time>}
        </div>
        {staff && <p>{t("处理原因", "Decision reason")} · {row.decision}</p>}
      </>}
  </article>;
}

function AppealCard({ row, staff, act }: { row: Appeal; staff: boolean; act: (task: Task) => void }) {
  const t = useT();
  const status = {
    hidden: t("已隐藏", "Hidden"), pending: t("申诉待复核", "Awaiting appeal review"),
    restored: t("已解除隐藏", "Restriction lifted"), upheld: t("维持隐藏", "Keep hidden"),
  }[row.status];
  return <article className="panel social-report">
    <div className="social-line">
      <b>#{row.id} · {row.kind === "post" ? t("动态", "Post") : t("评论", "Comment")} #{row.item_id}</b>
      <strong>{status}</strong>
      {row.withdrawn && <span>{t("作者已撤回", "Withdrawn by author")}</span>}
    </div>
    <p className="social-body">{row.text}</p>
    <div className="social-line"><b>{t("隐藏类别", "Restriction category")} · {policies(t)[row.policy]}</b>
      <time>{utc(row.hidden_at, true)} UTC</time></div>
    {staff && <p>{t("处理原因", "Decision reason")} · {row.notes}</p>}
    {row.appealed_at && <div>
      <div className="social-line"><b>{t("申诉理由", "Appeal reason")}</b><time>{utc(row.appealed_at, true)} UTC</time></div>
      <p className="social-body">{row.reason}</p>
    </div>}
    {row.reviewed_at && <div>
      <div className="social-line"><b>{t("复核答复", "Review response")}</b><time>{utc(row.reviewed_at, true)} UTC</time></div>
      <p className="social-body">{row.response}</p>
    </div>}
    {staff && row.status === "pending" && (row.can_review ? <div className="social-line">
      <button className="outline" onClick={() => act({ item: row, action: "uphold" })}>{t("维持隐藏", "Keep hidden")}</button>
      <button className="primary" onClick={() => act({ item: row, action: "restore" })}>{t("解除隐藏", "Lift restriction")}</button>
    </div> : <p>{t("请由另一位审核员处理。", "A different moderator must handle this case.")}</p>)}
    {!staff && (row.status === "hidden" || row.status === "pending") && <div className="social-line">
      {!row.withdrawn && <button className="outline" onClick={() => act({
        item: { id: row.item_id, text: row.text }, action: "withdraw",
      })}>{t("撤回", "Withdraw")}</button>}
      {row.status === "hidden" && <button className="primary" onClick={() => act({ item: row, action: "appeal" })}>
        {t("提交申诉", "Submit appeal")}</button>}
    </div>}
  </article>;
}

type Tab = "reports" | "cases" | "appeals";
type ListProps = { owner: string; tab: Tab; second: boolean };

function CaseList({ owner, tab, second }: ListProps) {
  const t = useT();
  const personal = tab === "cases";
  const path = personal && second ? "/my-reports" : "/" + tab;
  const pager = useSocialPage<MyReport | Report | Appeal>(owner, path, personal ? {} : { view: second ? "closed" : "open" });
  const { data, isError, refetch } = pager.query;
  const [review, setReview] = useState<Task>();
  if (isError || !data) return <Loading retry={isError ? () => void refetch() : undefined} />;
  return <div className="social-list">
    {!data.items.length && <p className="social-empty">{path === "/cases" ? t("暂无隐藏记录", "No restrictions")
      : path === "/appeals" ? t("暂无申诉", "No appeals") : t("暂无举报", "No reports")}</p>}
    {data.items.map(row => "policy" in row ? <AppealCard key={row.id} row={row} staff={!personal} act={setReview} />
      : <ReportCard key={row.id} row={row} act={setReview} />)}
    <Pager {...pager} />
    {review && <ReviewDialog task={review} close={() => setReview(undefined)} owner={owner} />}
  </div>;
}

export function CaseCenter({ owner, tab }: Pick<ListProps, "owner" | "tab">) {
  const t = useT();
  const [second, setSecond] = useState(false);
  return <div className="social-reports">
    <div className="money-switch">
      <button aria-pressed={!second} onClick={() => setSecond(false)}>
        {tab === "cases" ? t("隐藏与申诉", "Restrictions and appeals") : t("待处理", "Pending")}</button>
      <button aria-pressed={second} onClick={() => setSecond(true)}>
        {tab === "cases" ? t("我的举报", "My reports") : t("已处理", "Reviewed")}</button>
    </div>
    <CaseList owner={owner} tab={tab} second={second} key={Number(second)} />
  </div>;
}
