import type { Translate } from "../language";

const labels = {
  console: ["实名认证审核", "Identity review", "Análise de identidade", "本人確認の審査"],
  not_requested: ["未提交", "Not submitted", "Não enviada", "未申請"],
  pending: ["待人工审核", "Pending manual review", "Aguardando análise manual", "手動審査待ち"],
  approved: ["人工审核通过", "Manual review approved", "Análise manual aprovada", "手動審査に承認済み"],
  rejected: ["已驳回", "Rejected", "Recusada", "却下"],
  needs_documents: ["待补件", "More documents needed", "Documentos adicionais necessários", "追加書類が必要"],
  materials_checked: ["已核对材料", "Materials checked", "Documentos conferidos", "書類確認済み"],
  identity_mismatch: ["身份资料不一致", "Identity details do not match", "Dados de identidade divergentes", "本人情報が一致しません"],
  eligibility_not_met: ["不符合审核条件", "Review requirements not met", "Requisitos da análise não atendidos", "審査条件を満たしていません"],
  document_missing: ["缺少必要材料", "Required material is missing", "Faltam documentos obrigatórios", "必要書類が不足しています"],
  document_unreadable: ["材料不清晰，请补充清晰版本", "Please provide a legible copy", "Envie uma cópia legível", "鮮明な書類を提出してください"],
  document_expired: ["材料已过期，请补充有效版本", "Please provide a current document", "Envie um documento válido", "有効な書類を提出してください"],
  manualOnly: ["身份资料仅供人工审核，真实充值和提现尚未开通。", "Identity materials are used for manual review only. Real deposits and withdrawals are unavailable.", "Os dados de identidade são usados apenas na análise manual. Depósitos e saques reais estão indisponíveis.", "本人確認資料は手動審査専用です。実際の入出金は未開通です。"],
  intakeUnavailable: ["证件资料提交暂未开通。", "Document submission is unavailable.", "O envio de documentos está indisponível.", "書類の提出はご利用いただけません。"],
  adminReviewOnly: ["当前登录的是管理员账户。请用普通账户提交证件资料，或前往审核页面处理用户申请。", "You are signed in as an administrator. Use a customer account to submit documents, or open the review queue to review submissions.", "Você entrou como administrador. Use uma conta de cliente para enviar documentos ou abra a fila para analisar solicitações.", "管理者としてログインしています。書類の提出には一般アカウントをご利用ください。申請は審査ページで確認できます。"],
  approvedHint: ["此账户已通过实名认证，无需再次提交。", "This account is verified. You do not need to submit documents again.", "Esta conta já foi verificada. Não é necessário reenviar os documentos.", "このアカウントの本人確認は完了しています。書類の再提出は不要です。"],
  pendingHint: ["资料已收到，等待人工审核。", "Your documents were received and are awaiting manual review.", "Seus documentos foram recebidos e aguardam análise manual.", "書類を受け付けました。手動審査をお待ちください。"],
  retention: ["材料加密保存，审核决定保存后清除。未处理的材料在 30 天后失效，并由系统定期清除。", "The submission is encrypted and removed after a decision. Unreviewed materials expire after 30 days and are removed by regular cleanup.", "Os dados são criptografados e removidos após a decisão. Envios sem análise expiram em 30 dias e são removidos pela limpeza periódica.", "書類は暗号化され、審査決定後に削除されます。未審査の書類は30日後に期限切れとなり、定期的に削除されます。"],
  front: ["证件正面", "Front of document", "Frente do documento", "身分証の表面"],
  back: ["证件背面", "Back of document", "Verso do documento", "身分証の裏面"],
  legalName: ["真实姓名", "Full legal name", "Nome completo", "氏名"],
  documentType: ["证件类型", "Document type", "Tipo de documento", "本人確認書類の種類"],
  documentNumber: ["证件号码", "Document number", "Número do documento", "本人確認書類の番号"],
  identity_card: ["身份证", "Identity card", "Carteira de identidade", "身分証明書"],
  passport: ["护照", "Passport", "Passaporte", "パスポート"],
  driver_license: ["驾驶证", "Driver’s license", "Carteira de motorista", "運転免許証"],
  passportPage: ["护照资料页", "Passport information page", "Página de dados do passaporte", "パスポートの顔写真ページ"],
  selfie: ["手持证件自拍", "Selfie holding the document", "Selfie segurando o documento", "本人確認書類を持った自撮り"],
  selfieOptional: ["手持证件自拍（选填）", "Selfie holding the document (optional)", "Selfie segurando o documento (opcional)", "本人確認書類を持った自撮り（任意）"],
  reviewStatus: ["认证状态", "Verification status", "Status da verificação", "本人確認の状態"],
  detailsError: ["请核对姓名、证件类型、证件号码和所需照片。", "Check your name, document type, number and required photos.", "Confira o nome, o tipo e o número do documento e as fotos obrigatórias.", "氏名、書類の種類、番号、必要な写真を確認してください。"],
  photoHint: ["支持 JPG、PNG 和 WebP，每张原图不超过 5 MB。", "Upload JPG, PNG or WebP photos up to 5 MB each.", "Envie fotos em JPG, PNG ou WebP de até 5 MB cada.", "JPG、PNG、WebPに対応し、各画像は5MBまでです。"],
  photoError: ["照片无法处理，请重新选择清晰的证件照片。", "The photo could not be processed. Select a clear document photo.", "Não foi possível processar a foto. Selecione uma imagem nítida.", "画像を処理できません。鮮明な書類の写真を選択してください。"],
  photoTooLarge: ["证件照片超过 5 MB，请缩小后重新选择。", "The document photo exceeds 5 MB. Resize it and select it again.", "A foto do documento ultrapassa 5 MB. Redimensione e selecione novamente.", "書類の写真が5MBを超えています。縮小してから再度選択してください。"],
  photoFormat: ["请选择 JPG、PNG 或 WebP 格式的证件照片。", "Select a JPG, PNG, or WebP document photo.", "Selecione uma foto do documento em JPG, PNG ou WebP.", "JPG、PNG、WebP形式の書類の写真を選択してください。"],
  open: ["查看并审核", "Open review", "Abrir análise", "審査を開く"],
  expired: ["没有可查看的材料，请重新上传。", "There are no current materials. Upload new copies.", "Não há documentos disponíveis. Envie novas cópias.", "書類がありません。再度アップロードしてください。"],
  submit: ["提交认证", "Submit for verification", "Enviar para verificação", "本人確認を申請"],
  submitting: ["正在提交认证…", "Submitting verification…", "Enviando verificação…", "本人確認を送信中…"],
  resubmit: ["材料已补充，重新申请", "Materials provided, request review again", "Documentos complementados, solicitar nova análise", "書類を追加したので再申請"],
  resubmitHint: ["请查看审核原因，重新提交身份资料和所需照片。", "Review the reason and resubmit your identity details and the requested photos.", "Confira o motivo e reenvie os dados de identidade e as fotos solicitadas.", "審査理由を確認し、本人情報と必要な写真を再提出してください。"],
  approve: ["通过", "Approve", "Aprovar", "承認"],
  reject: ["驳回", "Reject", "Recusar", "却下"],
  requestDocuments: ["要求补件", "Request more documents", "Solicitar documentos adicionais", "追加書類を依頼"],
} as const;

export const identityReviewPt = Object.fromEntries(Object.values(labels).map(([zh, , pt]) => [zh, pt]));
export const identityReviewJa = Object.fromEntries(Object.values(labels).map(([zh, , , ja]) => [zh, ja]));
export const identityText = (t: Translate) => (key: keyof typeof labels) => {
  const [zh, en] = labels[key];
  return t(zh, en);
};

export const decisions = {
  approved: { action: "approve", reasons: ["materials_checked"] },
  rejected: { action: "reject", reasons: ["identity_mismatch", "eligibility_not_met"] },
  needs_documents: { action: "requestDocuments", reasons: ["document_missing", "document_unreadable", "document_expired"] },
} as const;

export type IdentityDecision = keyof typeof decisions;
export type IdentityReason = (typeof decisions)[IdentityDecision]["reasons"][number];
export type IdentityStatus = "not_requested" | "pending" | IdentityDecision;
export const documentTypes = ["identity_card", "passport", "driver_license"] as const;
export type DocumentType = typeof documentTypes[number];

export function isIdentityReason(reason: string): reason is IdentityReason {
  return Object.values(decisions).some(option => option.reasons.some(value => value === reason));
}
