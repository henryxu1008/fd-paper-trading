import type { Translate } from "../language";

const labels = {
  title: ["真实 USDT 资金", "Real USDT funding", "Fundos reais em USDT", "実資金のUSDT管理"],
  closed: ["主网资金通道尚未接通。", "Mainnet funding is unavailable.", "O canal de fundos na rede principal está indisponível.", "メインネットの入出金は未開通です。"],
  noTrading: ["实盘下单尚未开通。", "Live orders are unavailable.", "As ordens reais estão indisponíveis.", "実取引の発注は未開通です。"],
  network: ["TRON 主网（TRC-20）", "TRON mainnet (TRC-20)", "Rede principal TRON (TRC-20)", "TRONメインネット（TRC-20）"],
  available: ["真实可用余额", "Available real balance", "Saldo real disponível", "実資金の利用可能残高"],
  held: ["真实冻结余额", "Reserved real balance", "Saldo real reservado", "実資金の拘束残高"],
  deposit: ["充值申请", "Deposit request", "Solicitação de depósito", "入金申請"],
  withdrawal: ["提现申请", "Withdrawal request", "Solicitação de saque", "出金申請"],
  pending: ["待审核", "Pending review", "Aguardando análise", "審査待ち"],
  approved: ["已通过，待打款", "Approved, awaiting payout", "Aprovado, aguardando pagamento", "承認済み・送金待ち"],
  rejected: ["已驳回", "Rejected", "Recusada", "却下"],
  credited: ["已入账", "Credited", "Creditado", "入金済み"],
  paid: ["已打款", "Paid", "Pago", "送金済み"],
  address: ["收款地址", "Receiving address", "Endereço de recebimento", "入金先アドレス"],
  destination: ["提现地址", "Withdrawal address", "Endereço de saque", "出金先アドレス"],
  amount: ["金额（USDT）", "Amount (USDT)", "Valor (USDT)", "金額（USDT）"],
  ticket: ["充值咨询会话编号", "Deposit conversation ID", "Número da conversa sobre depósito", "入金相談の会話番号"],
  history: ["真实资金记录", "Real funding history", "Histórico de fundos reais", "実資金の履歴"],
  empty: ["暂无记录", "No records", "Nenhum registro", "履歴はありません"],
  begin: ["创建充值申请", "Create deposit request", "Criar solicitação de depósito", "入金申請を作成"],
  verify: ["核对链上到账", "Verify on-chain transfer", "Conferir transferência na rede", "オンチェーン送金を確認"],
  approve: ["通过提现审核", "Approve withdrawal", "Aprovar saque", "出金を承認"],
  reject: ["驳回提现申请", "Reject withdrawal", "Recusar saque", "出金を却下"],
  verifyPayout: ["核对链上打款", "Verify on-chain payout", "Conferir pagamento na rede", "オンチェーン出金を確認"],
  tx: ["交易哈希（TxID）", "Transaction hash (TxID)", "Hash da transação (TxID)", "取引ハッシュ（TxID）"],
  log: ["转账事件序号", "Transfer event index", "Índice do evento de transferência", "送金イベント番号"],
  reason: ["审核备注", "Review note", "Observação da análise", "審査メモ"],
  password: ["管理员当前密码", "Administrator’s current password", "Senha atual do administrador", "管理者の現在のパスワード"],
  confirm: ["确认操作", "Confirm action", "Confirmar ação", "操作を確認"],
  cancel: ["取消", "Cancel", "Cancelar", "キャンセル"],
  previous: ["上一页", "Previous", "Anterior", "前へ"],
  next: ["下一页", "Next", "Próxima", "次へ"],
  saved: ["操作已保存。", "Saved.", "Salvo.", "保存しました。"],
  walletFunds: ["请先通过资金中心处理真实余额或未完成的充值。", "Resolve your real balance or pending deposit in the funding center first.", "Resolva o saldo real ou o depósito pendente na central de fundos.", "資金管理で実残高または処理中の入金を先に対応してください。"],
} as const;

export const realFundingPt = Object.fromEntries(Object.values(labels).map(([zh, , pt]) => [zh, pt]));
export const realFundingJa = Object.fromEntries(Object.values(labels).map(([zh, , , ja]) => [zh, ja]));
export const realFundingText = (t: Translate, portuguese = false) => (key: keyof typeof labels) => {
  const [zh, en, pt] = labels[key];
  return portuguese ? pt : t(zh, en);
};
