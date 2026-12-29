import type { Translate } from "../language";

const messages = {
  mode: ["客户试用 · 仅模拟交易", "Customer trial · Paper trading only", "お試し環境 · 模擬取引のみ"],
  scope: ["仅使用虚拟资金，无法真实充提或接入交易所。", "Virtual funds only. No real deposits, withdrawals or exchange connections.", "仮想資金のみです。実際の入出金や取引所への接続はできません。"],
  persistence: ["订单和流水由试用服务器保存。关闭浏览器不会撤销委托。", "The trial server stores orders and history. Closing your browser does not cancel orders.", "注文と履歴は試用サーバーに保存されます。ブラウザーを閉じても注文は取り消されません。"],
  signup: ["受邀注册", "Join by invitation", "招待で登録"],
  activation: ["请用受邀邮箱和邮件中的一次性邀请码注册，邀请码在 24 小时内有效。", "Enter the invited email address and the one-time code from your invitation. It expires in 24 hours.", "招待先メールアドレスと招待メールのワンタイムコードを入力してください。有効期限は24時間です。"],
  invitation: ["邮箱邀请码", "Email invitation code", "メールの招待コード"],
  format: ["32 位，仅限 0–9 和 A–F", "32 characters, 0–9 and A–F", "32文字の英数字（0～9、A～F）"],
  verified: ["已验证试用邮箱", "Trial email verified", "招待先メールアドレスを確認しました"],
  optional: ["可用已验证的邮箱找回密码，也可以保存一份备用恢复码。", "You can recover your account by email or save a recovery code as a backup.", "確認済みのメールで再設定できます。予備の復旧コードも保存できます。"],
  byEmail: ["通过邮箱找回", "Recover by email", "メールで再設定"],
  byRecovery: ["使用已保存的恢复码", "Use a saved recovery code", "保存済みの復旧コードを使う"],
  recoveryHint: ["请输入注册时验证过的邮箱。我们会向符合条件的账户发送一次性重置码。", "Enter your verified email. Eligible accounts will receive a one-time reset code.", "登録時に確認したメールアドレスを入力してください。対象のアカウントに再設定コードを送信します。"],
  sendCode: ["发送重置码", "Send reset code", "再設定コードを送信"],
  haveCode: ["已有重置码", "I already have a reset code", "再設定コードを入力"],
  newCode: ["重新申请重置码", "Request another code", "再設定コードを再申請"],
  sent: ["如果该邮箱符合条件，您将收到一封邮件。请在 15 分钟内使用最新的重置码。", "If eligible, you will receive an email. Use the latest code within 15 minutes.", "対象の場合はメールが届きます。最新のコードを15分以内に使用してください。"],
  resetHint: ["请输入邮件中的重置码。重置后，恢复码、所有登录会话和 API 令牌都会失效。", "Enter the code from your email. Resetting your password invalidates your recovery code, all sessions and API tokens.", "メールで届いたコードを入力してください。再設定すると復旧コード、全セッション、APIトークンが無効になります。"],
  resetCode: ["邮箱重置码", "Email reset code", "メールの再設定コード"],
  resetDone: ["密码已重置。请使用新密码登录。", "Password reset. Sign in with your new password.", "再設定しました。新しいパスワードでログインしてください。"],
  batch: ["试用批次", "Trial batch", "試用グループ"],
  batchHelp: ["可用汉字、字母、数字、短横线和下划线。重发会保留原批次。", "Use letters, digits, Chinese characters, hyphens or underscores. Resends keep the original batch.", "漢字、英数字、ハイフン、下線が使えます。再送時は元のグループを維持します。"],
  allBatches: ["全部批次", "All batches", "全グループ"],
  bootstrap: ["初始账户", "Initial account", "初期アカウント"],
  funnel: ["客户试用进度", "Customer progress", "顧客の進捗"],
  funnelHelp: ["按受邀邮箱去重，含已过期和已撤销邀请，不含初始账户。", "Includes expired and revoked invites. Each customer address counts once. Excludes the initial account.", "期限切れ・取り消し済みを含み、メールアドレス単位で集計します。初期アカウントは除きます。"],
  invited: ["已邀请", "Invited", "招待済み"],
  activated: ["已验证", "Verified", "確認済み"],
  signedIn: ["首次登录", "Signed in", "初回ログイン"],
  funded: ["练习金到账", "Funded", "練習資金付与"],
  firstOrder: ["首单已受理", "First order accepted", "初注文受付済み"],
  milestone: ["最近进度", "Latest step", "最新の進捗"],
  conversion: ["首单转化率", "First order rate", "初注文率"],
  trial_batch_conflict: ["此邮箱已属于其他试用批次，请从原邀请记录重发。", "Already in another batch. Resend from the original invitation.", "他のグループに登録済みです。元の招待から再送してください。"],
  invites: ["客户试用邀请", "Customer trial invitations", "お試し環境への招待"],
  invite: ["邀请客户", "Invite customer", "顧客を招待"],
  inviteHint: ["邀请码仅发送至受邀邮箱，24 小时内有效。再次发送会使该邮箱的旧邀请码失效。", "Only the invited address receives the code. It lasts 24 hours. Sending again replaces the previous code.", "招待先メールのみに24時間有効なコードを送信します。再送時は以前のコードが無効になります。"],
  send: ["发送邀请", "Send invitation", "招待を送信"],
  resend: ["重新邀请", "Reinvite", "再招待"],
  revoke: ["撤销邀请", "Revoke invitation", "招待を取り消す"],
  revokeHint: ["撤销后，该邀请码将无法用于注册。", "Revoking this code prevents registration with it.", "取り消すと、このコードで登録できなくなります。"],
  registered: ["已注册", "Registered", "登録済み"],
  pending: ["待注册", "Pending", "登録待ち"],
  limit: ["试用名额", "Trial capacity", "お試し定員"],
  expires: ["邀请到期时间", "Invitation expires", "招待の有効期限"],
  used: ["已使用", "Used", "使用済み"],
  expired: ["已过期", "Expired", "期限切れ"],
  revoked: ["已撤销", "Revoked", "取消済み"],
  noInvites: ["尚无试用邀请", "No trial invitations yet", "招待はありません"],
  inviteDone: ["邀请已提交，请提醒客户查看邮箱。", "Invitation submitted. Ask the customer to check their inbox.", "招待を受け付けました。メールの確認を依頼してください。"],
  revokedDone: ["已撤销试用邀请", "Trial invitation revoked", "お試し招待を取り消しました"],
  uncertain: ["结果暂时无法确认。请先刷新邀请列表核对状态。", "Result unconfirmed. Refresh the invitation list before trying again.", "結果を確認できません。再操作の前に招待一覧を更新してください。"],
  trial_invalid_code: ["请检查邮箱和验证码，确认使用的是最新且未过期的邮件。", "Check the email address and code. Use the latest unexpired email.", "メールアドレスとコードを確認し、最新の有効なメールを使用してください。"],
  trial_capacity: ["试用名额已满，请联系管理员。", "The trial is full. Contact the administrator.", "定員に達しました。管理者にお問い合わせください。"],
  trial_unavailable: ["试用服务暂时不可用，请稍后重试。", "Trial service unavailable. Try again later.", "現在ご利用いただけません。後でもう一度お試しください。"],
  trial_invalid_email: ["请输入有效的试用邮箱。", "Enter a valid trial email address.", "有効なメールアドレスを入力してください。"],
  trial_already_registered: ["此邮箱已有试用账户。", "This address already has a trial account.", "このメールアドレスは登録済みです。"],
  trial_invitation_closed: ["邀请已失效，请刷新后核对状态。", "Invitation closed. Refresh to check its status.", "招待は無効です。更新して状態を確認してください。"],
  trial_password: ["试用密码须为 12 至 128 个字符。", "Use 12 to 128 characters for the trial password.", "パスワードは12～128文字で入力してください。"],
  trial_required: ["客户试用仅限受邀邮箱注册。", "Only invited email addresses can join the trial.", "招待されたメールアドレスでのみ登録できます。"],
} as const;

export function trialLabel(key: keyof typeof messages): [string, string] {
  const [zh, en] = messages[key];
  return [zh, en];
}

export const trialErrors = Object.fromEntries((Object.keys(messages) as (keyof typeof messages)[])
  .filter(key => key.startsWith("trial_")).map(key => [key, trialLabel(key)]));
export const trialJa = Object.fromEntries(Object.values(messages).map(([zh, , ja]) => [zh, ja]));
export const trialText = (t: Translate) => (key: keyof typeof messages) => t(...trialLabel(key));
