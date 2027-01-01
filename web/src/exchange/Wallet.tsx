import { usePortal } from "./portal";
import { useTrial } from "./TrialProvider";
import { privacyText } from "./locales/privacy";
import { optionText } from "./locales/timedOptions";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { IconArrowRight, IconChevronLeft, IconChevronRight, IconLogout } from "@tabler/icons-react";
import {
  IconWallet, IconArrowsExchange, IconReceipt, IconId, IconShieldCheck, IconChartLine, IconNotebook,
  IconTarget, IconScale, IconChartPie, IconUsers, IconBulb, IconFlask, IconDatabase, IconRobot, IconSparkles,
  IconBell, IconHeadset, IconGift, IconDeviceMobile, IconLock, IconSettings, IconCode, IconLink, IconActivity,
  IconLayoutDashboard, IconUserPlus, IconServer, IconChevronDown, IconCalendar, IconWorld,
} from "@tabler/icons-react";
import "./profile-page.css";
import "./wallet-home.css";
import "./terminal.css";
import "./terminal-responsive.css";
import { api, signOut } from "../api/client";
import { useExchange } from "./data";
import { amount, pairName, routeFor, signed, tone, utc } from "./format";
import { sideLabel, useT } from "./language";
import { templateName } from "./strategyLabels";
import { LanguageSelect } from "./LanguageSelect";
import { PersonalSpace } from "./PersonalSpace";
import { InstallButton } from "./Install";
import { AssetIcon, Loading } from "./ui";
import { AssetOverview } from "./AssetOverview";
import { CsvButton } from "./CsvButton";
import { EntryDetail, entryLabel } from "./EntryDetail";
import { PositionDialog, RiskSummary, type PositionAction } from "./Protection";
import { percent, RiskMonitor } from "./ContractRisk";
import { useLocalOrderActions } from "./LocalOrderActions";
import { SpotProgress } from "./SpotProgress";
import { activityScope, manualFilters, panelTabs, receiptTab, type ActivityTab as Tab, type ActivityRequest } from "./activityModel";
import type { Entry, Ledger, Portfolio, Product } from "./types";

const pnl = (value: string | null | undefined) =>
  value == null ? "—" : <span className={tone(value)}>{signed(value, 6)}</span>;

export function Table({ columns, rows }: {
  columns: string[];
  rows: { key: string | number; cells: ReactNode[] }[];
}) {
  const t = useT();
  if (!rows.length) return <p className="empty">{t("暂无记录", "No records yet")}</p>;
  return <div className="records"><table>
    <thead><tr>{columns.map(name => <th key={name}>{name}</th>)}</tr></thead>
    <tbody>{rows.map(row => <tr key={row.key}>{row.cells.map((cell, i) =>
      <td key={columns[i]} data-label={columns[i]}>{cell}</td>)}</tr>)}</tbody>
  </table></div>;
}

export function Pair({ symbol, product = "spot" }: { symbol: string; product?: Product }) {
  const { snapshot } = useExchange();
  const market = snapshot?.markets.find(m => m.symbol === symbol);
  return <Link className="pair-inline" to={routeFor(product, symbol)}>
    {market ? <><AssetIcon market={market} size={21} />{pairName(market)}</> : symbol}
  </Link>;
}

function LedgerTable({ wallet, fixed }: { wallet: Portfolio; fixed?: string }) {
  const t = useT();
  const [params] = useSearchParams();
  const [section, setSection] = useState(() => ["assets", "copy", "trading"].includes(params.get("section") ?? "") ? params.get("section")! : "all");
  const [leader, setLeader] = useState(section === "copy" ? params.get("leader") ?? undefined : undefined);
  const [symbol, setSymbol] = useState(() => {
    if (fixed) return fixed;
    const pair = params.get("symbol") ?? "";
    return /^[A-Z]{5,12}$/.test(pair) ? pair : "";
  });
  const { snapshot } = useExchange();
  const filters = { section, leader, symbol: symbol || undefined };
  const [pages, setPages] = useState<number[]>([]);
  const [selected, setSelected] = useState<Entry>();
  const cursor = pages[pages.length - 1];
  const filtered = section !== "all" || !!symbol;
  const page = useQuery({
    queryKey: ["exchange", "portfolio", "history", wallet.user.id, cursor, filters],
    enabled: !!cursor || filtered,
    refetchInterval: filtered && !cursor ? 5000 : false,
    queryFn: async ({ signal }) => (await api.get<Ledger>("/exchange/history", {
      params: { before: cursor, ...filters }, signal, timeout: 10000,
    })).data,
  });
  const data = cursor || filtered ? page.data : wallet.history;
  const before = data?.before;
  return <>
    <div className="ledger-tools">
      <select aria-label={t("流水分类", "Event type")} value={section} onChange={e => {
        setSection(e.target.value); setLeader(undefined); setPages([]);
      }}>
        <option value="all">{t("全部流水", "All events")}</option>
        <option value="assets">{t("资金与兑换", "Funding & conversions")}</option>
        <option value="trading">{t("自主交易", "Manual trades")}</option>
        <option value="copy">{t("策略与跟单", "Strategies & copying")}</option>
      </select>
      <select disabled={!!fixed} aria-label={t("交易对筛选", "Market filter")} value={symbol} onChange={e => {
        setSymbol(e.target.value); setPages([]);
      }}>
        <option value="">{t("全部交易对", "All markets")}</option>
        {snapshot?.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
      </select>
      {leader && <button className="outline" onClick={() => { setLeader(undefined); setPages([]); }}>{leader} ×</button>}
      <CsvButton report="history" params={filters} name={section} />
    </div>
    {data ? <Table columns={[
      t("时间 (UTC)", "Time (UTC)"), t("事件", "Event"), t("交易对", "Pair"),
      t("数量", "Size"), t("价格", "Price"), t("手续费", "Fee"), t("已实现损益", "Realized P&L"),
      t("交易账户变动", "Trading change"), t("交易账户余额", "Trading cash"),
    ]} rows={data.entries.map(e => ({
      key: e.sequence,
      cells: [<time dateTime={new Date(e.time * 1000).toISOString()}>{utc(e.time, true)}</time>,
        <button className="ledger-event" onClick={() => setSelected(e)}>{e.from_asset ? t("货币兑换", "Conversion") : entryLabel(e, t)}
          {e.leader && <small>· {e.bot ? (e.bot === "grid" ? t("现货网格", "Spot grid") : t("定额定投", "Recurring buy"))
            : e.alias || (e.template ? templateName(e.template, t) : e.leader)}</small>}
          {e.side && !e.leader && !["BUY", "SELL"].includes(e.kind) && <small>· {t(...sideLabel[e.side])}</small>}
          <IconChevronRight size={14} /></button>,
        e.symbol ? <Pair symbol={e.symbol} product={e.product} /> : e.from_asset ? e.from_asset + " → " + e.to_asset : "—",
        amount(e.quantity ?? e.sent ?? e.funding_change ?? e.budget), amount(e.price),
        amount(e.fee), pnl(e.realized_pnl), <span className={tone(e.amount)}>{amount(e.amount)}</span>, amount(e.balance)],
    }))} /> : <Loading retry={page.isError ? () => void page.refetch() : undefined} />}
    {selected && <EntryDetail entry={selected} onClose={() => setSelected(undefined)} />}
    <div className="ledger-nav"><small>{t("点击事件查看详情。金额为USDT，价格以交易对报价币计。", "Select an event for details. Cash in USDT, prices in quote currency.")}</small>
      {!!cursor && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
        <IconChevronLeft size={15} />{t("上一页", "Newer")}</button>}
      {!!before && <button className="outline" onClick={() => setPages([...pages, before])}>
        {t("下一页", "Older")}<IconChevronRight size={15} /></button>}
    </div>
  </>;
}

function Positions({ wallet, tab, fixed, buttons }: {
  wallet: Portfolio; tab: Tab; fixed?: string; buttons: ReturnType<typeof useLocalOrderActions>["buttons"];
}) {
  const [search] = useSearchParams();
  const [manage, setManage] = useState<{ id: string; initial: PositionAction }>();
  const { stale, busy, unavailable, snapshot } = useExchange();
  const t = useT();
  const active = wallet.active;
  const details = (id: string) => <Link className="text-action order-details"
    to={"/orders?order_id=" + encodeURIComponent(id)}>{t("订单详情", "Order details")}</Link>;
  const pair = t("交易对", "Pair"), quantity = t("数量", "Quantity"), action = t("操作", "Action");
  const mark = t("标记价格", "Mark"), side = t("方向", "Side"), value = t("浮动损益", "Unrealized P&L");
  const pending = busy || unavailable;
  const time = Math.max(wallet.time, snapshot?.time ?? 0);
  switch (tab) {
    case "holdings":
      return <Table columns={[pair, quantity, t("可卖", "Available"), t("持仓均价", "Avg. cost"), mark, t("市值", "Value"), value, action]}
        rows={wallet.holdings.map(h => ({ key: h.symbol, cells: [
          <Pair symbol={h.symbol} />, amount(h.quantity), amount(h.available), amount(h.avg_price), amount(h.mark),
          amount(h.value), pnl(h.unrealized_pnl),
          Number(h.available) > 0 ? <Link className="text-action" to={"/trade/" + h.symbol + "?side=sell#order"}>{t("卖出", "Sell")}</Link>
            : t("已冻结", "Locked"),
        ] }))} />;
    case "orders":
      return <Table columns={[pair, side, t("委托条件", "Conditions"), t("剩余数量", "Remaining"), mark, t("冻结", "Reserved"), t("委托时间 (UTC)", "Placed (UTC)"), action]}
        rows={active.filter(r => r.status === "PENDING").map(r => ({ key: r.id, cells: [
          <div><Pair symbol={r.symbol} product={r.product} />{details(r.id)}</div>, <>{t(...sideLabel[r.side])} {r.leverage && r.leverage + "×"}</>,
          <div className="pending-size">{r.limit_price && amount(r.limit_price)}
            <SpotProgress plan={r.plan} />
            {r.plan?.oco_leg === "limit" ? <small>{t("限价生效", "Limit active")}</small> :
              r.plan?.stop_price && <small>{r.plan.triggered_at ? t("已触发", "Triggered") : t("触发价", "Stop")} {amount(r.plan.stop_price)}</small>}
            <RiskSummary trade={r} /></div>,
          <div className="pending-size">{amount(r.quantity)}
            {r.plan?.original_quantity && <small>{t("委托总量", "Ordered")} {amount(r.plan.original_quantity)}</small>}</div>,
          amount(r.mark),
          r.side !== "SELL" ? amount(r.collateral) + " USDT" : amount(r.quantity) + " " + r.symbol.replace(/(USDT?|JPY)$/, ""),
          utc(r.created_at, true),
          buttons(r.id),
        ] }))} />;
    case "futures":
      return <>{wallet.risk && <RiskMonitor risk={wallet.risk} stale={stale || unavailable} />}
        <Table columns={[pair, side, quantity, t("开仓价", "Entry"), mark, t("强平价", "Liquidation"), t("保证金", "Margin"), value, action]}
        rows={active.filter(r => r.product === "futures" && r.status === "ACTIVE").map(r => ({ key: r.id, cells: [
          <div><Pair symbol={r.symbol} product={r.product} />{details(r.id)}</div>,
          <div className="contract-detail"><span className={r.side === "LONG" ? "up" : "down"}>{t(...sideLabel[r.side])} {r.leverage}×</span>
            <small>{r.margin_mode === "cross" ? t("全仓", "Cross") : t("逐仓", "Isolated")} · {r.position_mode === "one_way" ?
              t("单向", "One-way") : t("双向", "Hedge")}</small></div>,
          amount(r.quantity), <>{amount(r.entry_price)}<RiskSummary trade={r} /></>, amount(r.mark), amount(r.liquidation_price),
          <div className="contract-detail">{amount(r.collateral)}
            {r.maintenance_rate && <small>{t("维持率", "Maintenance")} {percent(r.maintenance_rate)}</small>}
            {Number(r.cross_offset) > 0 && <small>{t("全仓待抵扣", "Cross offset")} {amount(r.cross_offset)}</small>}
            {r.funding_rate && <small>{t("资金费率", "Funding rate")} {percent(r.funding_rate)}</small>}
            {r.plan?.funding && <small>{t("资金费 ", "Funding ")}{amount(r.plan.funding)}</small>}</div>, pnl(r.unrealized_pnl),
          <div className="position-actions">
            {r.plan?.exit && <small>{t("自动平仓中", "Closing")}</small>}
            <button className="text-action" disabled={pending || stale || r.fresh === false} onClick={() => setManage({ id: r.id, initial: "close" })}>
              {t("平仓", "Close")}</button>
            <button className="text-action" disabled={pending || stale || r.fresh === false || !!r.plan?.exit} onClick={() => setManage({ id: r.id, initial: "protect" })}>
              {t("止盈止损", "TP / SL")}</button>
            {r.margin_mode !== "cross" && <button className="text-action" disabled={pending || stale || r.fresh === false || !!r.plan?.exit} onClick={() => setManage({ id: r.id, initial: "margin" })}>
              {t("追加保证金", "Add margin")}</button>}
          </div>,
        ] }))} />{manage && <PositionDialog {...manage} close={() => setManage(undefined)} />}</>;
    case "options": {
      const options = active.filter(r => r.product === "options");
      const timed = options.filter(r => r.plan?.timed_return_bps != null);
      const legacy = options.filter(r => r.plan?.timed_return_bps == null);
      const w = optionText(t);
      return <>
      {timed.length > 0 && <Table columns={[pair, side, w("stake"), w("reference"), w("profit"),
        t("到期 (UTC)", "Expiry (UTC)"), t("剩余时间", "Time left")]}
        rows={timed.map(r => ({ key: r.id, cells: [
          <div><Pair symbol={r.symbol} product={r.product} />{details(r.id)}</div>,
          <span className={r.side === "CALL" ? "up" : "down"}>{t(...sideLabel[r.side])}</span>,
          amount(r.collateral) + " USDT", amount(r.entry_price), `${r.plan!.timed_return_bps! / 100}%`,
          r.expires_at && utc(r.expires_at, true), r.expires_at && r.expires_at > time ? (r.expires_at - time) + "s" : w("waiting"),
        ] }))} />}
      {(legacy.length > 0 || !timed.length) && <Table columns={[pair, side, quantity, t("行权价", "Strike"), mark, t("权利金", "Premium"), t("按现价到期损益", "P&L at current mark"),
        t("到期 (UTC)", "Expiry (UTC)"), t("剩余时间", "Time left")]}
        rows={legacy.map(r => ({ key: r.id, cells: [
          <div><Pair symbol={r.symbol} product={r.product} />{details(r.id)}</div>,
          <span className={r.side === "CALL" ? "up" : "down"}>{t(...sideLabel[r.side])}</span>,
          amount(r.quantity), amount(r.strike), amount(r.mark), amount(r.collateral), pnl(r.unrealized_pnl),
          r.expires_at && utc(r.expires_at, true), r.expires_at && r.expires_at > time ? (r.expires_at - time) + "s" : r.fresh === false ? t("等待有效报价结算", "Waiting for a valid settlement quote") : t("结算中", "Settling"),
        ] }))} />}
      </>;
    }
    case "history":
      return <LedgerTable key={JSON.stringify([fixed, search.get("section"), search.get("symbol"), search.get("leader"), wallet.reset_at])}
        wallet={wallet} fixed={fixed} />;
  }
}

export function Activity({ product, symbol, request, dedicated }: {
  product?: Product; symbol?: string; request?: ActivityRequest; dedicated?: boolean;
}) {
  const { portfolio, placed } = useExchange();
  const orders = useLocalOrderActions();
  const [onlyPair, setOnlyPair] = useState(false);
  const fixed = product && onlyPair ? symbol : undefined;
  const tabs = panelTabs(dedicated ? product : undefined);
  const wallet = portfolio && activityScope(portfolio, fixed, dedicated ? product : undefined);
  const last = useRef(placed);
  const ordersButton = useRef<HTMLButtonElement>(null);
  const lastRequest = useRef(request);
  const t = useT();
  const [params, setParams] = useSearchParams();
  const [local, setLocal] = useState<Tab>(!product || product === "spot" ? "holdings" : product);
  useEffect(() => {
    if (placed && placed !== last.current && product) {
      last.current = placed;
      const next = receiptTab(placed, product, symbol);
      if (next && !dedicated) setLocal(next);
    }
  }, [placed, product, symbol, dedicated]);
  useLayoutEffect(() => {
    if (!request || lastRequest.current === request) return;
    lastRequest.current = request;
    setLocal(request.tab);
    setOnlyPair(true);
    if (!request.focusOrders) return;
    ordersButton.current?.focus({ preventScroll: true });
    ordersButton.current?.parentElement?.scrollIntoView({ block: "start" });
  }, [request]);
  if (!wallet) return null;
  const tab = product ? tabs.includes(local) ? local : tabs[0] : tabs.find(id => id === params.get("tab")) ?? "history";
  const filters = dedicated && product ? manualFilters(product, fixed) :
    new URLSearchParams(symbol ? { symbol } : undefined);
  const history = "/orders?" + filters;
  const count = (product: Product) => wallet.active.filter(r => r.product === product && r.status === "ACTIVE").length;
  const options: Record<Tab, [string, number?]> = {
    holdings: [t("现货持仓", "Spot"), wallet.holdings.length],
    orders: [t("当前委托", "Open orders"), wallet.active.filter(r => r.status === "PENDING").length],
    futures: [t("合约持仓", "Perpetuals"), count("futures")],
    options: [t("期权持仓", "Options"), count("options")],
    history: [t("资金流水", "Ledger")],
  };
  return <section className="panel activity">
    <div className="category-tabs">{tabs.map(id => {
      const [label, total] = options[id];
      const suffix = total == null ? "" : " (" + total + ")";
      return <button key={id} ref={id === "orders" ? ordersButton : undefined} aria-label={label + suffix} aria-pressed={tab === id}
        onClick={() => product ? setLocal(id) : setParams({ tab: id })}>
        {label}{suffix && <span className={total === 0 ? "zero-count" : undefined}>{suffix}</span>}
      </button>;
    })}</div>
    {product && symbol && <div className="pair-scope">
      <label><input type="checkbox" checked={onlyPair} onChange={e => setOnlyPair(e.target.checked)} />
        {t("仅看当前交易对", "Current pair only")} · {symbol}</label>
      {dedicated && product === "options" ?
        <Link to={history + "&status=EXPIRED"}>{t("已结算订单", "Settled orders")}</Link> :
        <Link to={history}>{dedicated ? t("委托记录", "Order history") : t("该交易对订单", "Pair orders")}</Link>}
      <Link to={"/review?" + filters}>{dedicated ? t("盈亏复盘", "Review P&L") : t("该交易对复盘", "Pair review")}</Link>
    </div>}
    {tab === "orders" && !wallet.active.some(row => row.status === "PENDING") ?
      <div className="empty">
        <p>{t("没有未成交委托", "No open orders")}</p>
        <Link className="text-action" to={symbol ? history : "/orders"}>
          {t("查看最近成交", "View recent fills")} <IconArrowRight size={15} />
        </Link>
      </div> : <Positions wallet={wallet} tab={tab} fixed={fixed} buttons={orders.buttons} />}
    {orders.editor}
  </section>;
}

export function Protected({ children }: { children: (p: Portfolio) => ReactNode }) {
  const { signedIn, portfolio, refresh, walletFailed } = useExchange();
  const { pathname, search } = useLocation();
  if (!signedIn) return <Navigate to="/login" replace state={{ from: pathname + search }} />;
  return portfolio ? <>{children(portfolio)}</> : <Loading retry={walletFailed ? refresh : undefined} />;
}

export function Wallet() {
  const t = useT();
  return <Protected>{wallet => <div className="wallet-home">
    <div className="wh-title"><h1>{t("我的钱包", "My wallet")}</h1>
      <Link to="/account">{t("账户中心", "Account")}<IconChevronRight size={16}/></Link>
    </div>
    <AssetOverview wallet={wallet} />
    <Activity />
    <p className="wallet-note">{t("权益按最近标记价格计算，未扣预计平仓费用。期权仅按内在价值计价。账户额度无现金价值。",
      "Equity uses the last marks before closing fees. Options are valued at intrinsic value. All funds are virtual.")}</p>
  </div>}</Protected>;
}

export function ProfilePage() {
  const { permissions } = usePortal(useExchange().portfolio?.user.id);
  const trial = useTrial();
  const t = useT();
  const navigate = useNavigate();
  const [expanded, setExpanded] = useState(false);
  function shortcut(to: string, label: string, Icon: typeof IconWallet) {
    return <Link to={to}><Icon size={23} stroke={1.7} aria-hidden="true"/><span>{label}</span>
      <IconChevronRight size={16} aria-hidden="true"/></Link>;
  }

  return <Protected>{wallet => <div className="account-home">
    <div className="ac-title"><h1>{t("账户中心", "Account")}</h1>
      <button onClick={() => { signOut(); navigate("/"); }}><IconLogout size={17}/>{t("退出登录","Log out")}</button>
    </div>
    <section className="ac-identity">
      <div className="ac-avatar" aria-hidden="true">{wallet.user.email.slice(0,1).toUpperCase()}</div>
      <div className="ac-person">
        <strong><span className="ac-email-label">{t("邮箱","Email")}</span>{wallet.user.email}</strong>
        <small><IconCalendar size={15}/>{t("注册日期","Registered")} · {wallet.user.created_at.slice(0,10)}</small>
      </div>
      <div className="ac-actions">
        <div className="ac-language"><IconWorld size={18}/><LanguageSelect label={t("显示语言","Display language")}/></div>
        <Link className="primary" to="/wallet"><IconWallet size={19}/>{t("我的钱包","Wallet")}</Link>
      </div>
    </section>
    <div className="ac-shortcuts">
      {shortcut("/funding",t("资金中心","Funding center"),IconArrowsExchange)}
      {shortcut("/orders",t("订单中心","Order center"),IconReceipt)}
      {shortcut("/funding?service=identity",t("实名认证","Identity verification"),IconId)}
      {shortcut("/security",t("安全中心","Security"),IconShieldCheck)}
    </div>
    <div className="ac-groups">
      <section>
        <h2>{t("账户服务","Account services")}</h2>
        {shortcut("/messages",t("消息中心","Messages"),IconBell)}
        {shortcut("/support",t("在线客服","Support"),IconHeadset)}
        {shortcut("/activities",t("活动中心","Activities"),IconGift)}
        {shortcut("/mobile",t("移动设置","Mobile settings"),IconDeviceMobile)}
        {trial && shortcut("/security#privacy",privacyText(t)("title"),IconLock)}
        {trial === false && shortcut("/invitations",t("邀请返佣","Invitations"),IconUserPlus)}
        <InstallButton className="ac-install"/>
      </section>
      <section>
        <h2>{t("交易与复盘","Trading & review")}</h2>
        {shortcut("/review",t("交易复盘","Trade review"),IconChartLine)}
        {shortcut("/journal",t("交易日志","Trading journal"),IconNotebook)}
        {shortcut("/discipline",t("交易纪律","Trading discipline"),IconTarget)}
        {shortcut("/accounting",t("资金对账","Reconciliation"),IconScale)}
        {shortcut("/stress",t("组合分析","Portfolio analysis"),IconChartPie)}
        {shortcut("/assistant",t("AI 交易助手","AI assistant"),IconSparkles)}
      </section>
      <section>
        <h2>{t("策略与工具","Strategies & tools")}</h2>
        {shortcut("/copy-trading?tab=mine",t("我的跟单","Following"),IconUsers)}
        {shortcut("/strategies",t("策略中心","Strategies"),IconBulb)}
        {shortcut("/bots",t("网格与定投","Grid & DCA"),IconRobot)}
        {shortcut("/research",t("量化回测","Research"),IconFlask)}
        {shortcut("/data-center",t("数据中心","Data center"),IconDatabase)}
      </section>
    </div>
    {(trial === false || wallet.user.is_admin || permissions.length>0) && <div className="ac-extra">
      {(wallet.user.is_admin || permissions.length>0) && shortcut("/admin",t("管理后台","Administration"),IconSettings)}
      {(wallet.user.is_admin || permissions.includes("support")) && shortcut("/support?staff=1",t("客服工作台","Support desk"),IconHeadset)}
      {trial === false && <>
        {shortcut("/developer",t("开放平台","Developer platform"),IconCode)}
        {shortcut("/connections",t("交易所测试账户","Exchange test trading"),IconLink)}
        <div className="ac-live">{shortcut("/venues",t("交易所实盘","Live accounts"),IconActivity)}</div>
        <a href="/classic/"><IconLayoutDashboard size={20}/>{t("经典工作台 · 独立资金账户","Classic workspace · Separate balances")}</a>
      </>}
    </div>}
    <div className="ac-space">
      <button aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
        <IconServer size={19}/>{t("个人空间","Personal workspace")}<IconChevronDown size={18}/>
      </button>
      {expanded && <PersonalSpace owner={wallet.user.id}/>}
    </div>
  </div>}</Protected>;
}
