import { useSiteText } from "./TrialProvider";
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Dialog } from "./Dialog";
import { useExchange } from "./data";
import { useT } from "./language";
import { policies, useSocialWrite } from "./socialData";
import type { CopyPlan } from "./types";

function TextEntry({ label, value, change, max }: {
  label: string; value: string; change: (value: string) => void; max: number;
}) {
  return <label className="social-field">
    <span>{label}<small>{Array.from(value).length} / {max}</small></span>
    <textarea aria-label={label} rows={max > 280 ? 5 : 3} value={value} required
      onChange={e => change(Array.from(e.target.value).slice(0, max).join(""))} />
  </label>;
}

interface Props { owner: string; close: () => void }

export function Composer({ owner, me, close, submitted, draft }: Props & {
  me: string; submitted: () => void;
  draft: { post: number } | { plans: CopyPlan[]; publication: string };
}) {
  const site = useSiteText();
  const t = useT();
  const replying = "post" in draft;
  const [text, setText] = useState("");
  const [consent, setConsent] = useState(false);
  const [selected, setSelected] = useState(replying ? "" : draft.publication);
  const { write, error, busy } = useSocialWrite(owner);
  const plans = replying ? [] : draft.plans.filter(p =>
    p.origin === "strategy" && p.publication_id && p.status === "RUNNING");
  const attached = plans.find(p => p.publication_id === selected);
  const unavailable = !!selected && !attached;
  const valid = text.trim() && consent && !unavailable;
  const title = replying ? t("发布评论", "Post comment") : t("发布动态", "Publish post");
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid) return;
    const path = replying ? "/posts/" + draft.post + "/comments" : "/posts";
    if (await write(path, { text: text.trim(), consent, ...(attached && { publication_id: attached.publication_id }) })) {
      submitted();
    }
  }
  return <Dialog title={title} busy={busy} close={close}>
    <form className="money-form social-form" onSubmit={submit}>
      <fieldset disabled={busy}>
        <p>{t("社区身份", "Community name")} · <b>{me}</b></p>
        <TextEntry label={replying ? t("评论内容", "Comment") : t("动态内容", "Post")}
          value={text} change={setText} max={replying ? 280 : 500} />
        {!replying && <>
          <label className="social-field">{t("附上公开策略", "Attach a public strategy")}
            <select value={selected} onChange={e => { setSelected(e.target.value); setConsent(false); }}>
              <option value="">{t("仅文字", "Text only")}</option>
              {unavailable && <option value={selected} disabled>{t("策略不可用", "Strategy unavailable")}</option>}
              {plans.map(p => <option key={p.id} value={p.publication_id}>{p.alias} · {p.symbol}</option>)}
            </select>
          </label>
          {unavailable ? <p className="down" role="alert">{t("此策略已撤回或无法跟随。", "This strategy is unavailable for copying.")}</p>
            : !plans.length ? <Link className="text-action" to="/strategies?tab=mine">
              {t("在我的策略中公开运行中的策略", "Publish a running strategy in My strategies")}</Link>
            : attached && <p>{t("该策略的公开别名会关联到你的社区主页。策略下架后，相关动态及评论随之隐藏。",
              "This strategy’s public alias will link to your profile. Withdrawing the strategy hides this post and its comments.")}</p>}
        </>}
        <p>{t("请勿填写邮箱、账户凭据或真实资金信息。", "Keep emails, credentials and real financial details private.")}</p>
        <p>{t("内容遭举报时，管理员可在撤回后复核原文。",
          "If reported, the original text remains available to moderators after withdrawal.")}</p>
        <label className="mirror">
          <input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />
          {site?.("consent") ?? t("确认向本机测试账户的所有登录用户公开以上内容和社区身份。",
            "Share this content and my community name with all signed-in users of this practice venue.")}
        </label>
      </fieldset>
      {error && <p role="alert" className="down">{error}</p>}
      <button className="primary" disabled={busy || !valid}>{title}</button>
    </form>
  </Dialog>;
}

export type Task = {
  item: { id: number; text: string };
  action: "withdraw" | "report" | "hide" | "dismiss" | "appeal" | "restore" | "uphold";
};

export function ReviewDialog({ owner, close, task }: Props & { task: Task }) {
  const t = useT();
  const { portfolio } = useExchange();
  const { busy, error, write } = useSocialWrite(owner);
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [policy, setPolicy] = useState("other");
  const { item, action } = task;
  const reviewing = action === "restore" || action === "uphold";
  const moderation = reviewing || action === "hide" || action === "dismiss";
  const valid = action === "withdraw" || (Array.from(reason.trim()).length >= 3 && (!moderation || password.length > 0));
  const title = {
    withdraw: t("撤回内容", "Withdraw content"), report: t("举报内容", "Report content"),
    hide: t("隐藏内容", "Hide content"), dismiss: t("驳回举报", "Dismiss report"),
    appeal: t("提交申诉", "Submit appeal"), restore: t("解除隐藏", "Lift restriction"),
    uphold: t("维持隐藏", "Keep hidden"),
  }[action];
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid) return;
    const path = reviewing ? "/appeals/" + item.id + "/resolve" : action === "appeal" ? "/cases/" + item.id + "/appeal"
      : moderation ? "/reports/" + item.id + "/resolve" : "/items/" + item.id + "/" + action;
    const changes = action === "withdraw" ? {} : {
      reason: reason.trim(), ...(moderation && { action }), ...(action === "hide" && { policy }),
    };
    if (await write(path, changes, moderation ? password : undefined)) close();
    setPassword("");
  }
  return <Dialog title={title} busy={busy} close={close}>
    <form className="money-form social-form" onSubmit={submit}>
      <blockquote>{item.text}</blockquote>
      {(action === "withdraw" || action === "hide") && <p>
        {t("内容将从社区和收藏中移除。若为动态，其评论也会隐藏。策略的公开状态不变。",
          "Removes this content from the feed and bookmarks. Comments on a removed post are hidden. Strategy listings stay unchanged.")}
      </p>}
      {action === "dismiss" && <p>{t("驳回只会关闭这条举报。", "Dismissing closes only this report.")}</p>}
      {action === "appeal" && <p>{t("每次隐藏仅可申诉一次。申诉将由另一位审核员复核，举报人看不到你的说明。",
        "You can appeal each restriction once. A different moderator will review it. Reporters cannot see your appeal.")}</p>}
      {action === "restore" && <p>{t("已撤回的内容、已下架的策略分享和不可见动态下的评论仍不会公开。",
        "Withdrawn content, delisted strategies and comments on unavailable posts stay private.")}</p>}
      {reviewing && <p>{t("复核答复会发给作者。请勿包含举报人信息、内部备注或账户信息。",
        "The author can read this response. Omit reporter details, staff notes and account information.")}</p>}
      {action === "withdraw" && <p>{t("内容遭举报时，管理员可在撤回后复核原文。",
        "If reported, the original text remains available to moderators after withdrawal.")}</p>}
      {action !== "withdraw" && <fieldset disabled={busy}>
        {action === "hide" && <label className="social-field">{t("隐藏类别（作者可见）", "Category visible to the author")}
          <select value={policy} onChange={e => setPolicy(e.target.value)}>
            {Object.entries(policies(t)).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
          </select>
        </label>}
        <TextEntry label={reviewing ? t("复核答复", "Review response") : action === "appeal" ? t("申诉理由", "Appeal reason")
          : moderation ? t("处理原因", "Decision reason") : t("举报原因", "Report reason")}
          value={reason} change={setReason} max={200} />
        <small>{t("请至少填写 3 个字符。", "Enter at least 3 characters.")}</small>
        {moderation && <label className="social-field">{portfolio?.user.is_admin
          ? t("管理员密码", "Administrator password") : t("当前密码", "Current password")}
          <input type="password" required maxLength={128} autoComplete="current-password" value={password}
            onChange={e => setPassword(e.target.value)} /></label>}
      </fieldset>}
      {error && <p role="alert" className="down">{error}</p>}
      <button className="primary" disabled={busy || !valid}>{t("确认", "Confirm")} · {title}</button>
    </form>
  </Dialog>;
}
