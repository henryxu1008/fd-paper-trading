import { pages, products } from "./routes";
import { routeFor } from "./format";
import { translate } from "./language";
import type { Product } from "./types";

type Label = [string, string];
const labels: Record<keyof typeof pages, Label> = {
  markets: ["行情", "Markets"], orders: ["订单中心", "Order center"], orderCenter: ["统一订单", "Unified orders"],
  review: ["交易复盘", "Trade review"], journal: ["交易日志", "Trading journal"], discipline: ["交易纪律", "Trading discipline"],
  accounting: ["资金对账", "Reconciliation"], stress: ["组合分析", "Portfolio analysis"],
  strategies: ["策略中心", "Strategies"], research: ["量化回测", "Research"], data: ["数据中心", "Data center"],
  leaders: ["模拟跟单", "Demo traders"], bots: ["网格与定投", "Grid & DCA"], assistant: ["AI 交易助手", "AI assistant"],
  social: ["交易社区", "Community"], activities: ["活动与大赛", "Activities & contests"], invites: ["邀请返佣", "Invitations"],
  messages: ["消息中心", "Messages"], support: ["在线客服", "Support"], wallet: ["我的钱包", "Wallet"],
  account: ["账户中心", "Account"], security: ["安全中心", "Security"], mobile: ["移动设置", "Mobile settings"],
  developer: ["开放平台", "Developer platform"], admin: ["管理后台", "Administration"],
  connections: ["交易所模拟盘", "Exchange test trading"], venues: ["交易所实盘", "Live accounts"],
};

export type Destination = { to: string; label: Label };
export type LinkGroup = { title: Label; links: Destination[] };

const page = (id: keyof typeof pages): Destination => ({ to: pages[id], label: labels[id] });

export function directory(symbol: string | undefined, signedIn: boolean, canManage: boolean) {
  const primary: Destination[] = [
    page("markets"),
    { to: routeFor("spot", symbol ?? "BTCUSDT"), label: ["现货交易", "Spot"] },
    { to: routeFor("futures", symbol ?? "XAUUSD"), label: ["合约交易", "Futures"] },
    { to: routeFor("options", symbol ?? "XAUUSD"), label: ["期权", "Options"] },
    page("orders"),
  ];
  const more: LinkGroup[] = [
    { title: ["交易与复盘", "Trading & review"], links: [
      page("orderCenter"), page("review"), page("journal"), page("discipline"), page("stress"), page("accounting"),
    ] },
    { title: ["策略与跟单", "Strategies & copy trading"], links: [
      { ...page("assistant"), to: pages.assistant + (symbol ? "?symbol=" + symbol : "") },
      page("strategies"), page("research"), page("bots"), page("leaders"), page("data"),
    ] },
    { title: ["社区与活动", "Community & events"], links: [
      page("social"), { to: pages.leaders + "?tab=traders", label: ["社区交易员", "Community traders"] },
      page("activities"), page("invites"),
    ] },
    { title: ["服务", "Services"], links: [
      page("support"), { to: "/#faq", label: ["常见问题", "FAQ"] }, { to: "/#app", label: ["安装应用", "Install app"] },
      page("mobile"), page("developer"),
    ] },
  ];
  const profile: LinkGroup[] = [
    { title: ["常用功能", "Shortcuts"], links: [
      page("orders"), page("wallet"), { to: pages.wallet + "?tab=history", label: ["资金流水", "Ledger"] },
      { to: pages.leaders + "?tab=mine", label: ["我的跟单", "Following"] }, page("messages"),
    ] },
    { title: ["账户与安全", "Account & security"], links: [
      page("account"), page("security"), page("mobile"), ...(signedIn && canManage ? [page("admin")] : []),
    ] },
    { title: ["账户服务", "Account services"], links: [page("connections"), page("venues")] },
  ];
  const buy: Destination = { to: routeFor("spot", "BTCUSDT") + "?side=buy", label: ["买币", "Buy crypto"] };
  const quick = [page("orders"), page("review"), page("wallet")];
  const all = [...primary, ...more.flatMap(group => group.links), buy,
    ...(signedIn ? profile.flatMap(group => group.links) : [page("wallet"), page("account")]),
  ];
  return { primary, more, profile, quick, buy, searchable: [...new Map(all.map(item => [item.to, item])).values()] };
}

export type Directory = ReturnType<typeof directory>;

export function activeProduct(pathname: string) {
  return (Object.keys(products) as Product[]).find(p => pathname.toLowerCase().startsWith(products[p] + "/"));
}

const normalize = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\s/-]/g, "");

export function findPages(nav: Directory, term: string) {
  const key = normalize(term);
  if (!key) return nav.quick;
  return nav.searchable.filter(item =>
    Object.values(translate).some(t => normalize(t(...item.label)).includes(key)));
}
