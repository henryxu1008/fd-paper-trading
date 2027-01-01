import type { Translate } from "../language";

const labels = {
  title: ["资金中心", "Funding center", "Central de fundos", "資金管理"],
  intro: ["管理身份认证、USDT 充值与提现。", "Manage identity verification and USDT deposits and withdrawals.", "Gerencie a verificação de identidade, depósitos e saques em USDT.", "本人確認とUSDTの入出金を管理します。"],
  unavailable: ["尚未开通", "Unavailable", "Indisponível", "未開通"],
  wallet: ["练习钱包", "Practice wallet", "Carteira de prática", "練習ウォレット"],
  separated: ["练习余额和真实资金分开管理。", "Practice balances and real funds are kept separate.", "O saldo de prática fica separado dos fundos reais.", "練習残高と実際の資金は別々に管理されます。"],
  services: ["资金服务", "Funding services", "Serviços de fundos", "資金サービス"],
  identity: ["实名认证", "Identity verification", "Verificação de identidade", "本人確認"],
  identityHint: ["巴西个人账户身份核验", "Verify an individual account in Brazil", "Verifique uma conta de pessoa física no Brasil", "ブラジルの個人口座を確認"],
  deposit: ["充值", "Deposit", "Depositar", "入金"],
  depositHint: ["从外部钱包转入 USDT", "Receive USDT from an external wallet", "Receba USDT de uma carteira externa", "外部ウォレットからUSDTを受け取る"],
  depositUnavailable: ["充值尚未开通，没有可用的充值地址。请勿转账。", "Deposits are unavailable. There is no deposit address. Do not send funds.", "Os depósitos ainda não estão disponíveis. Não há endereço de depósito. Não envie fundos.", "入金は未開通で、入金先アドレスはありません。送金しないでください。"],
  withdraw: ["提现", "Withdraw", "Sacar", "出金"],
  withdrawHint: ["将 USDT 转至外部钱包", "Send USDT to an external wallet", "Envie USDT para uma carteira externa", "外部ウォレットにUSDTを送る"],
  withdrawUnavailable: ["提现尚未开通。练习余额不能转至外部钱包。", "Withdrawals are unavailable. Practice funds cannot be sent to an external wallet.", "Os saques ainda não estão disponíveis. O saldo de prática não pode ser enviado a uma carteira externa.", "出金は未開通です。練習残高を外部ウォレットに送金することはできません。"],
  records: ["资金记录", "Funding history", "Histórico de movimentações", "入出金履歴"],
  empty: ["开通后，充值和提现的状态会在这里显示。", "Deposit and withdrawal statuses will appear here once funding is available.", "Os estados dos depósitos e saques serão exibidos aqui quando o serviço estiver disponível.", "サービス開通後、入出金の状況がここに表示されます。"],
  siteLanguage: ["站点语言", "Site language", "Idioma do site", "サイトの言語"],
} as const;

export const fundingJa = Object.fromEntries(Object.values(labels).map(([zh, , , ja]) => [zh, ja]));
export const fundingText = (t: Translate, portuguese: boolean) => (key: keyof typeof labels) => {
  const [zh, en, pt] = labels[key];
  return portuguese ? pt : t(zh, en);
};
