import { pages, products, tradeSymbol } from "./routes";
import { routeFor } from "./format";
import { productLabel, translate, type Translate } from "./language";
import type { Product } from "./types";

type Label = [string, string];
const labels: Record<keyof typeof pages, Label> = {
  quick: ["快捷交易", "Quick trade"], markets: ["行情", "Markets"], orders: ["订单中心", "Order center"], orderCenter: ["统一订单", "Unified orders"],
  review: ["交易复盘", "Trade review"], journal: ["交易日志", "Trading journal"], discipline: ["交易纪律", "Trading discipline"],
  accounting: ["资金对账", "Reconciliation"], stress: ["组合分析", "Portfolio analysis"],
  funding: ["资金中心", "Funding center"],
  strategies: ["策略中心", "Strategies"], research: ["量化回测", "Research"], data: ["数据中心", "Data center"],
  leaders: ["跟单交易", "Copy trading"], bots: ["网格与定投", "Grid & DCA"], assistant: ["AI 交易助手", "AI assistant"],
  social: ["交易社区", "Community"], activities: ["活动与大赛", "Activities & contests"], invites: ["邀请返佣", "Invitations"],
  messages: ["消息中心", "Messages"], support: ["在线客服", "Support"], wallet: ["我的钱包", "Wallet"],
  account: ["账户中心", "Account"], security: ["安全中心", "Security"], mobile: ["移动设置", "Mobile settings"],
  developer: ["开放平台", "Developer platform"], admin: ["管理后台", "Administration"],
  adminIdentity: ["实名认证审核", "Identity review"],
  adminNile: ["Nile 到账对账", "Nile reconciliation"],
  adminRealFunding: ["真实 USDT 资金", "Real USDT funding"],
  connections: ["交易所测试账户", "Exchange test trading"], venues: ["交易所实盘", "Live accounts"],
};

export type Destination = { to: string; label: Label; keywords?: Label[] };
export type LinkGroup = { title: Label; links: Destination[]; icon?: "orders" | "capital" | "research" | "community" | "tools" | "help" };

const page = (id: keyof typeof pages): Destination => ({ to: pages[id], label: labels[id] });

export function directory(symbol: string | undefined, signedIn: boolean, canManage: boolean, local = true, isAdmin = false) {
  const primary: Destination[] = [
    page("markets"),
    { to: routeFor("spot", symbol ?? "BTCUSDT"), label: ["现货交易", "Spot"] },
    { to: routeFor("futures", symbol ?? "XAUUSD"), label: ["合约交易", "Futures"] },
    { to: routeFor("options", symbol ?? "XAUUSD"), label: ["期权", "Options"] },
    page("orders"),
  ];
  const more: LinkGroup[] = [
    { title: ["交易与复盘", "Trading & review"], icon: "orders", links: [
      { to: pages.wallet + "?tab=orders", label: ["管理挂单", "Manage open orders"],
        keywords: [["撤单", "Cancel order"], ["改单", "Replace order"], ["当前委托", "Open orders"], ["改价", "Amend price"]] },
      page("quick"), page("orderCenter"), page("review"), page("journal"),
    ] },
    { title: ["资金与风险", "Assets & risk"], icon: "capital", links: [
      ...(signedIn ? [{ ...page("funding"), keywords: [["实名认证", "Identity verification"],
        ["充值", "Deposit"], ["提现", "Withdrawal"]] as Label[] }] : []),
      { to: pages.wallet + "?tab=history", label: ["资金流水", "Ledger"] },
      page("accounting"), page("stress"), page("discipline"),
    ] },
    { title: ["量化研究", "Quant research"], icon: "research", links: [
      { ...page("research"), keywords: [["量化工作站", "Quant workstation"], ["策略优化", "Optimize strategy"]] },
      page("strategies"), page("data"), page("bots"),
    ] },
    { title: ["社区与活动", "Community & events"], icon: "community", links: [
      page("social"), { to: pages.leaders + "?tab=traders", label: ["社区交易员", "Community traders"] },
      page("activities"), ...(local ? [page("invites")] : []),
    ] },
    { title: ["工具与跟单", "Tools & copy trading"], icon: "tools", links: [
      { ...page("assistant"), to: pages.assistant + (symbol ? "?symbol=" + symbol : "") },
      page("leaders"), ...(local ? [page("developer")] : []), page("mobile"),
    ] },
    { title: ["服务", "Services"], icon: "help", links: [
      page("support"), page("messages"), { to: "/#faq", label: ["常见问题", "FAQ"] },
      { to: "/#app", label: ["安装应用", "Install app"] },
    ] },
  ];
  const profile: LinkGroup[] = [
    { title: ["常用功能", "Shortcuts"], links: [
      page("quick"), page("orders"), page("wallet"), { to: pages.wallet + "?tab=history", label: ["资金流水", "Ledger"] },
      { to: pages.leaders + "?tab=mine", label: ["我的跟单", "Following"] }, page("messages"),
    ] },
    { title: ["账户与安全", "Account & security"], links: [
      page("account"), page("security"), page("mobile"), ...(signedIn ? [page("funding")] : []),
      ...(signedIn && canManage ? [page("admin")] : []),
      ...(signedIn && isAdmin ? [page("adminIdentity"), page("adminNile"), page("adminRealFunding")] : []),
    ] },
  ];
  if (local) profile.push({ title: ["账户服务", "Account services"], links: [page("connections"), page("venues")] });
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

export function routeTitle(pathname: string, t: Translate) {
  const symbol = tradeSymbol(pathname);
  const product = activeProduct(pathname);
  if (symbol && pathname.toLowerCase().startsWith(pages.quick + "/")) return symbol + " · " + t(...labels.quick);
  if (symbol && product) return symbol + " · " + t(...productLabel[product]);
  const id = (Object.keys(pages) as (keyof typeof pages)[]).find(key => pages[key] === pathname.replace(/\/$/, ""));
  return id && t(...labels[id]);
}

const normalize = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\s/-]/g, "");

export function findPages(nav: Directory, term: string) {
  const key = normalize(term);
  if (!key) return nav.quick;
  return nav.searchable.filter(item =>
    [item.label, ...(item.keywords ?? [])].some(label =>
      Object.values(translate).some(t => normalize(t(...label)).includes(key))));
}
