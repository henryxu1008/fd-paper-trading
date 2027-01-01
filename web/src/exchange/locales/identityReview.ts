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
  manualOnly: ["CPF 和证件照片仅用于人工审核。真实充提尚未开通。", "CPF and document photos are used only for manual review. Real funding remains unavailable.", "O CPF e as fotos do documento são usados apenas na análise manual. Depósitos e saques reais continuam indisponíveis.", "CPFと身分証の写真は手動審査にのみ使用します。実際の入出金は未開通です。"],
  intakeUnavailable: ["证件资料提交暂未开通。", "Document submission is unavailable.", "O envio de documentos está indisponível.", "書類の提出はご利用いただけません。"],
  retention: ["材料加密保存，审核决定保存后清除。未处理的材料在 30 天后失效，并由系统定期清除。", "The submission is encrypted and removed after a decision. Unreviewed materials expire after 30 days and are removed by regular cleanup.", "Os dados são criptografados e removidos após a decisão. Envios sem análise expiram em 30 dias e são removidos pela limpeza periódica.", "書類は暗号化され、審査決定後に削除されます。未審査の書類は30日後に期限切れとなり、定期的に削除されます。"],
  front: ["证件正面", "Front of document", "Frente do documento", "身分証の表面"],
  back: ["证件背面（如有）", "Back of document (if applicable)", "Verso do documento (se houver)", "身分証の裏面（ある場合）"],
  photoHint: ["上传清晰的 JPG 或 PNG，每张原图不超过 12 MB。", "Use clear JPG or PNG photos up to 12 MB each.", "Use fotos nítidas em JPG ou PNG, de até 12 MB por arquivo.", "鮮明なJPGまたはPNGを使用してください。各画像は12MBまでです。"],
  photoError: ["照片无法处理，请选择清晰的 JPG 或 PNG。", "The photo could not be processed. Select a clear JPG or PNG.", "Não foi possível processar a foto. Selecione um JPG ou PNG nítido.", "画像を処理できません。鮮明なJPGまたはPNGを選択してください。"],
  invalidCpf: ["请检查 CPF 格式和校验位。", "Check the CPF format and digits.", "Confira o formato e os dígitos do CPF.", "CPFの形式と番号を確認してください。"],
  open: ["查看并审核", "Open review", "Abrir análise", "審査を開く"],
  expired: ["没有可查看的材料，请重新上传。", "There are no current materials. Upload new copies.", "Não há documentos disponíveis. Envie novas cópias.", "書類がありません。再度アップロードしてください。"],
  submit: ["申请人工审核", "Request manual review", "Solicitar análise manual", "手動審査を申請"],
  resubmit: ["材料已补充，重新申请", "Materials provided, request review again", "Documentos complementados, solicitar nova análise", "書類を追加したので再申請"],
  resubmitHint: ["请根据审核原因重新提交 CPF 和所需证件照片。", "Resubmit your CPF and the requested document photos.", "Reenvie o CPF e as fotos solicitadas do documento.", "審査理由を確認し、CPFと必要な書類の写真を再提出してください。"],
  approve: ["通过", "Approve", "Aprovar", "承認"],
  reject: ["驳回", "Reject", "Recusar", "却下"],
  requestDocuments: ["要求补件", "Request more documents", "Solicitar documentos adicionais", "追加書類を依頼"],
} as const;

export const identityReviewJa = Object.fromEntries(Object.values(labels).map(([zh, , , ja]) => [zh, ja]));
export const identityText = (t: Translate, portuguese = false) => (key: keyof typeof labels) => {
  const [zh, en, pt] = labels[key];
  return portuguese ? pt : t(zh, en);
};

export const decisions = {
  approved: { action: "approve", reasons: ["materials_checked"] },
  rejected: { action: "reject", reasons: ["identity_mismatch", "eligibility_not_met"] },
  needs_documents: { action: "requestDocuments", reasons: ["document_missing", "document_unreadable", "document_expired"] },
} as const;

export type IdentityDecision = keyof typeof decisions;
export type IdentityReason = (typeof decisions)[IdentityDecision]["reasons"][number];
export type IdentityStatus = "not_requested" | "pending" | IdentityDecision;

export function isIdentityReason(reason: string): reason is IdentityReason {
  return Object.values(decisions).some(option => option.reasons.some(value => value === reason));
}
