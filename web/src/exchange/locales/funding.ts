import type { Translate } from "../language";

const labels = {
  identitySummary: ["提交资料与查看进度", "Documents and review status", "Documentos e análise", "書類提出と審査状況"],
  depositSummary: ["申请充值与查看记录", "Deposit requests and history", "Solicitações e histórico de depósitos", "入金申請と履歴"],
  withdrawSummary: ["申请提现与查看进度", "Withdrawals and status", "Saques e andamento", "出金申請と状況"],
  preview: ["本机预览，请勿转入真实资金。", "Local preview. Do not send real funds.", "Prévia local. Não envie fundos reais.", "ローカルプレビューです。実際の資金を送金しないでください。"],
  title: ["资金中心", "Funding center", "Central de fundos", "資金管理"],
  intro: ["管理身份认证、USDT 充值与提现。", "Manage identity verification and USDT deposits and withdrawals.", "Gerencie a verificação de identidade, depósitos e saques em USDT.", "本人確認とUSDTの入出金を管理します。"],
  unavailable: ["尚未开通", "Unavailable", "Indisponível", "未開通"],
  wallet: ["账户钱包", "Account wallet", "Carteira da conta", "口座ウォレット"],
  separated: ["站内账户余额不可提现。", "Site account balances cannot be withdrawn.", "O saldo da conta na plataforma não pode ser sacado.", "サイト内の口座残高は出金できません。"],
  services: ["资金服务", "Funding services", "Serviços de fundos", "資金サービス"],
  identity: ["实名认证", "Identity verification", "Verificação de identidade", "本人確認"],
  deposit: ["充值", "Deposit", "Depositar", "入金"],
  depositHint: ["USDT 充值咨询", "USDT deposit inquiries", "Consultas sobre depósitos de USDT", "USDTの入金に関するお問い合わせ"],
  contactDepositSupport: ["联系充值客服", "Contact deposit support", "Fale com o suporte sobre depósitos", "入金について問い合わせる"],
  chatMessage: ["输入消息", "Write a message", "Escreva uma mensagem", "メッセージを入力"],
  newChat: ["开始新对话", "Start a new conversation", "Iniciar outra conversa", "新しい会話を開始"],
  backToDeposit: ["返回充值页", "Back to deposits", "Voltar para depósitos", "入金ページに戻る"],
  withdraw: ["提现", "Withdraw", "Sacar", "出金"],
  withdrawHint: ["将 USDT 转至外部钱包", "Send USDT to an external wallet", "Envie USDT para uma carteira externa", "外部ウォレットにUSDTを送る"],
  records: ["资金记录", "Funding history", "Histórico de movimentações", "入出金履歴"],
  empty: ["开通后，充值和提现的状态会在这里显示。", "Deposit and withdrawal statuses will appear here once funding is available.", "Os estados dos depósitos e saques serão exibidos aqui quando o serviço estiver disponível.", "サービス開通後、入出金の状況がここに表示されます。"],
} as const;

export const fundingPt = Object.fromEntries(Object.values(labels).map(([zh, , pt]) => [zh, pt]));
export const fundingJa = Object.fromEntries(Object.values(labels).map(([zh, , , ja]) => [zh, ja]));
export const fundingText = (t: Translate) => (key: keyof typeof labels) => {
  const [zh, en] = labels[key];
  return t(zh, en);
};
