import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useMatch, useNavigate } from "react-router-dom";
import { IconChevronDown, IconHeadset, IconLogout, IconMessageCircleFilled, IconSearch, IconUserCircle, IconX } from "@tabler/icons-react";
import { signOut } from "../api/client";
import { useExchange } from "./data";
import { findMarkets, pairName } from "./format";
import { htmlLang, useLanguage, useT } from "./language";
import { LanguageSelect } from "./LanguageSelect";
import { Bell, MobileDock, NewMessage } from "./Navigation";
import { AssetIcon, Brand, Change, Closed, Quote, usePopover } from "./ui";
import { FAQ } from "./help";
import { usePortal } from "./portal";
import { pages } from "./routes";

function Search() {
  const { snapshot } = useExchange();
  const { open, setOpen, root } = usePopover();
  const input = useRef<HTMLInputElement>(null);
  const [term, setTerm] = useState("");
  const [highlight, setHighlight] = useState(0);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const target = pathname.startsWith("/trade/") ? "/trade/" : pathname.startsWith("/options/") ? "/options/" : "/futures/";
  const t = useT();
  const matches = findMarkets(snapshot?.markets ?? [], term).slice(0, 8);
  const reset = () => { setTerm(""); setHighlight(0); setOpen(false); input.current?.blur(); };
  return <div className={"site-search" + (open ? " showing" : "")} ref={root}>
    <button className="icon-button search-trigger" aria-label={t("搜索", "Search")} aria-expanded={open}
      onClick={() => { setOpen(true); requestAnimationFrame(() => input.current?.focus()); }}>
      <IconSearch size={18} />
    </button>
    <div className="search-field">
      <IconSearch size={16} />
      <input ref={input} type="search" value={term} placeholder={t("搜索币种 / 商品 / 股票", "Find a market")}
        aria-label={t("搜索交易对", "Search pairs")} role="combobox" aria-expanded={open}
        aria-controls="pair-results" aria-autocomplete="list"
        aria-activedescendant={open && matches[highlight] ? "search-" + matches[highlight].symbol : undefined}
        onChange={e => { setTerm(e.target.value); setOpen(true); setHighlight(0); }}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}
        onKeyDown={e => {
          if (e.key === "Escape") { e.preventDefault(); reset(); }
          if (e.key === "Enter" && matches[highlight]) {
            navigate(target + matches[highlight].symbol);
            reset();
          }
          if (matches.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            const next = (highlight + (e.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
            setHighlight(next);
            document.getElementById("search-" + matches[next].symbol)?.scrollIntoView({ block: "nearest" });
          }
        }} />
      <button className="search-close" aria-label={t("收起搜索", "Close search")} onClick={reset}><IconX size={16} /></button>
    </div>
    {open && <div className="dropdown results" role="listbox" id="pair-results">
      {!matches.length && <p>{t("未找到交易对", "No markets found")}</p>}
      {matches.map((m, index) => <Link to={target + m.symbol} key={m.symbol} role="option"
        aria-selected={index === highlight} id={"search-" + m.symbol} onClick={reset}
        onMouseEnter={() => setHighlight(index)}>
        <AssetIcon market={m} size={21} /><b>{pairName(m)}</b><span>{t(m.name_zh, m.name)}</span>
      </Link>)}
    </div>}
  </div>;
}

function Profile() {
  const { portfolio } = useExchange();
  const portal = usePortal(portfolio?.user.id);
  const t = useT();
  const { open, setOpen, root } = usePopover();
  const navigate = useNavigate();
  return <div className="user-menu" ref={root}>
    <button className="outline" aria-expanded={open} aria-label={t("账户菜单", "Profile menu")} onClick={() => setOpen(!open)}>
      <IconUserCircle size={20} /><IconChevronDown size={13} />
    </button>
    {open && <div className="dropdown" onClick={() => setOpen(false)}>
      <p>{portfolio?.user.email}</p>
      <Link to="/account">{t("账户中心", "Account")}</Link>
      <Link to="/security">{t("安全中心", "Security")}</Link>
      <Link to="/mobile">{t("移动设置", "Mobile settings")}</Link>
      <Link to="/developer">{t("开放平台", "Developer platform")}</Link>
      <Link to="/connections">{t("交易所模拟盘", "Exchange test trading")}</Link>
      <Link className="down" to={pages.venues}>{t("交易所实盘", "Live accounts")}</Link>
      {(portfolio?.user.is_admin || portal.permissions.length > 0) && <Link to="/admin">{t("管理后台", "Administration")}</Link>}
      <Link to="/assistant">{t("AI 交易助手", "AI assistant")}</Link>
      <Link to={pages.orderCenter}>{t("统一订单", "Unified orders")}</Link>
      <Link to="/orders">{t("订单中心", "Order center")}</Link>
      <Link to="/review">{t("交易复盘", "Trade review")}</Link>
      <Link to="/journal">{t("交易日志", "Trading journal")}</Link>
      <Link to="/discipline">{t("交易纪律", "Trading discipline")}</Link>
      <Link to="/stress">{t("组合分析", "Portfolio analysis")}</Link>
      <Link to="/accounting">{t("资金对账", "Reconciliation")}</Link>
      <Link to="/bots">{t("网格与定投", "Grid & DCA")}</Link>
      <Link to="/strategies">{t("策略中心", "Strategies")}</Link>
      <Link to="/research">{t("量化回测", "Research")}</Link>
      <Link to="/social">{t("交易社区", "Community")}</Link>
      <Link to="/data-center">{t("数据中心", "Data center")}</Link>
      <Link to="/activities">{t("活动中心", "Activities")}
        {!!portal.data?.announcements.length && <small>{t("公告", "Notices")} · {portal.data.announcements.length}</small>}
      </Link>
      <Link to="/invitations">{t("邀请返佣", "Invitations")}</Link>
      <Link to="/support">{t("在线客服", "Support")}</Link>
      <Link to="/messages">{t("消息中心", "Messages")}</Link>
      <Link to="/wallet">{t("我的钱包", "Wallet")}</Link>
      <Link to="/wallet?tab=history">{t("资金流水", "Ledger")}</Link>
      <Link to="/copy-trading?tab=mine">{t("我的跟单", "Following")}</Link>
      <button onClick={() => { signOut(); navigate("/"); }}><IconLogout size={16} />{t("退出登录", "Log out")}</button>
    </div>}
  </div>;
}

function Header({ onHelp }: { onHelp: () => void }) {
  const t = useT();
  const { signedIn, snapshot } = useExchange();
  const { open, setOpen, root } = usePopover();
  const { pathname, search } = useLocation();
  const symbol = snapshot?.markets.find(m => pathname.toUpperCase().endsWith("/" + m.symbol))?.symbol;
  const from = ["/login", "/register", "/recover"].includes(pathname) ? "/" : pathname + search;
  return <header className={"site-header" + (signedIn ? " authenticated" : "")}>
    <Brand />
    <nav aria-label={t("主要导航", "Main navigation")}>
      <Link to="/trade/BTCUSDT?side=buy">{t("买币", "Buy crypto")}</Link>
      <NavLink to="/markets">{t("行情", "Markets")}</NavLink>
      <Link className={pathname.startsWith("/futures/") ? "active" : ""} to={"/futures/" + (symbol ?? "XAUUSD")}>{t("合约交易", "Futures")}</Link>
      <Link className={pathname.startsWith("/options/") ? "active" : ""} to={"/options/" + (symbol ?? "XAUUSD")}>{t("期权", "Options")}</Link>
      <Link className={pathname.startsWith("/trade/") ? "active" : ""} to={"/trade/" + (symbol ?? "BTCUSDT")}>{t("现货交易", "Spot")}</Link>
      <div className="more" ref={root}
        onMouseEnter={e => { if (e.currentTarget.matches(":hover") && matchMedia("(hover: hover)").matches) setOpen(true); }}
        onMouseLeave={() => setOpen(false)}>
        <button aria-expanded={open} onClick={e => setOpen(!open || e.detail > 0 && matchMedia("(hover: hover)").matches)}>
          {t("更多", "More")}<IconChevronDown size={13} />
        </button>
        {open && <div className="dropdown" onClick={() => setOpen(false)}>
          <Link to={"/assistant" + (symbol ? "?symbol=" + symbol : "")}>{t("AI 交易助手", "AI assistant")}</Link>
          <Link to="/copy-trading">{t("模拟跟单", "Demo traders")}</Link>
          <Link to="/strategies">{t("策略中心", "Strategies")}</Link>
          <Link to="/research">{t("量化回测", "Research")}</Link>
          <Link to="/data-center">{t("数据中心", "Data center")}</Link>
          <Link to="/bots">{t("网格与定投", "Grid & DCA")}</Link>
          <Link to="/stress">{t("组合分析", "Portfolio analysis")}</Link>
          <Link to="/accounting">{t("资金对账", "Reconciliation")}</Link>
          <Link to="/copy-trading?tab=traders">{t("社区交易员", "Community traders")}</Link>
          <Link to="/social">{t("交易社区", "Community")}</Link>
          <Link to="/activities">{t("活动与大赛", "Activities & contests")}</Link>
          <Link to="/invitations">{t("邀请返佣", "Invitations")}</Link>
          <Link to="/support">{t("在线客服", "Support")}</Link>
          <Link to="/#faq">{t("常见问题", "FAQ")}</Link>
          <Link to="/#app">{t("安装应用", "Install app")}</Link>
          <Link to="/mobile">{t("移动设置", "Mobile settings")}</Link>
          <Link to="/developer">{t("开放平台", "Developer platform")}</Link>
          <Link to="/wallet">{t("我的钱包", "Wallet")}</Link>
          <Link to="/account">{t("账户中心", "Account")}</Link>
          <a href="/classic/">{t("经典工作台", "Classic workspace")}</a>
        </div>}
      </div>
    </nav>
    <Search />
    <div className="header-right">
      <button className="outline help-trigger" onClick={onHelp} aria-label={t("帮助中心", "Help center")}>
        <IconHeadset size={17} /><span>{t("帮助中心", "Help")}</span>
      </button>
      <LanguageSelect />
      {signedIn ? <>
        <Link className="primary wallet-link" to="/wallet">{t("我的钱包", "Wallet")}</Link>
        <Bell />
        <Profile />
      </> : <>
        <Link className="outline" to="/login" state={{ from }}>{t("登录", "Log in")}</Link>
        <Link className="primary register-link" to="/register" state={{ from }}>
          {t("注册", "Sign up")}<span>{t("，领取 10,000 模拟 USDT", " · 10,000 practice USDT")}</span>
        </Link>
      </>}
    </div>
  </header>;
}

export function Ticker({ product = "futures" }: { product?: "trade" | "futures" }) {
  const { snapshot } = useExchange();
  return <div className="ticker">
    {snapshot?.rules.tickers.map(symbol => {
      const m = snapshot.markets.find(m => m.symbol === symbol);
      return m && <Link key={symbol} to={"/" + product + "/" + symbol}>
        <span>{pairName(m)}{product === "futures" && <Closed market={m} />}</span>
        <strong><Quote market={m} /></strong><Change market={m} />
      </Link>;
    })}
  </div>;
}

function Footer({ onHelp }: { onHelp: () => void }) {
  const t = useT();
  return <footer className="site-footer">
    <div className="footer-columns">
      <div><Brand /><p>{t("多市场模拟交易平台", "Multi-market paper trading")}</p>
        <p>{t("本机与交易所模拟盘各自独立，均不使用真实资金。", "Local and exchange simulations are separate. Both use virtual funds.")}</p>
      </div>
      <section><h4>{t("探索", "Explore")}</h4>
        <Link to="/markets">{t("行情", "Markets")}</Link>
        <Link to="/futures/XAUUSD">{t("合约交易", "Futures")}</Link>
        <Link to="/options/XAUUSD">{t("期权", "Options")}</Link>
        <Link to="/trade/BTCUSDT">{t("现货交易", "Spot")}</Link>
        <Link to="/copy-trading">{t("模拟跟单", "Demo traders")}</Link>
      </section>
      <section><h4>{t("产品", "Products")}</h4>
        <Link to="/markets?cat=commodities">{t("大宗商品", "Commodities")}</Link>
        <Link to="/markets?cat=crypto">{t("加密货币", "Crypto")}</Link>
        <Link to="/markets?cat=stock">{t("股票", "Stocks")}</Link>
        <Link to="/markets?cat=forex">{t("外汇", "Forex")}</Link>
      </section>
      <section><h4>{t("服务", "Services")}</h4>
        <Link to="/wallet">{t("我的钱包", "Wallet")}</Link>
        <Link to="/account">{t("账户中心", "Account")}</Link>
        <Link to="/#app">{t("安装应用", "Install app")}</Link>
        <Link to="/messages">{t("消息中心", "Messages")}</Link>
        <a href="/classic/">{t("经典工作台", "Classic workspace")}</a>
      </section>
      <section><h4>{t("支持", "Support")}</h4>
        <Link to="/support">{t("在线客服", "Support")}</Link>
        <button onClick={onHelp}>{t("帮助中心", "Help center")}</button>
        <Link to="/#faq">{t("常见问题", "FAQ")}</Link>
        <a href="/third-party/lightweight-charts-4.2.3/NOTICE">TradingView</a>
      </section>
      <section><h4>{t("练习规则", "Practice rules")}</h4>
        <p>{t("模拟交易不产生真实资产所有权。所有时间均为 UTC。交易结果仅供练习。", "Simulations confer no ownership. All times are UTC. For practice only.")}</p>
      </section>
    </div>
    <div className="footer-credit">© FD Paper · {t("图表由", "Charts by")} <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView Lightweight Charts™</a> {t("提供", "")}</div>
  </footer>;
}

function FloatingHelp({ open }: { open: () => void }) {
  const t = useT();
  const [covered, setCovered] = useState(false);
  useEffect(() => {
    // The header always contains Help. Hide the duplicate when prices or actions would sit underneath it.
    const regions = document.querySelectorAll(".trend-cards, .market-overview, .homepage .faq, .auth-form");
    const check = () => {
      setCovered(Array.from(regions).some(region => {
        const rect = region.getBoundingClientRect();
        return rect.top < innerHeight - 12 && rect.bottom > innerHeight - 82 && rect.right > innerWidth - 92;
      }));
    };
    const resize = new ResizeObserver(check);
    regions.forEach(region => resize.observe(region));
    window.addEventListener("scroll", check, { passive: true });
    window.addEventListener("resize", check);
    check();
    return () => {
      window.removeEventListener("scroll", check);
      window.removeEventListener("resize", check);
      resize.disconnect();
    };
  }, []);
  return <button hidden={covered} className="floating-help" aria-label={t("打开常见问题", "Open help")}
    onClick={open}><IconMessageCircleFilled size={26} /></button>;
}

export default function Shell() {
  const t = useT();
  const { lang } = useLanguage();
  const { marketFailed, walletFailed, refresh, snapshot, streaming, offline } = useExchange();
  const connections = useMatch(pages.connections);
  const live = !!useMatch(pages.venues);
  const center = !!useMatch(pages.orderCenter);
  const { pathname, hash } = useLocation();
  const help = useRef<HTMLDialogElement>(null);
  const showHelp = () => help.current?.showModal();
  useEffect(() => {
    document.documentElement.lang = htmlLang(lang);
    document.title = center ? t("统一订单", "Unified orders") + " · FD Paper"
      : live ? t("交易所实盘", "Live accounts") + " · FD Paper"
      : t("FD Paper · 多市场模拟交易", "FD Paper · Multi-market simulator");
  }, [lang, t, live, center]);
  useEffect(() => {
    if (hash) {
      requestAnimationFrame(() => document.getElementById(hash.slice(1))?.scrollIntoView());
    } else {
      window.scrollTo(0, 0);
    }
    help.current?.close();
  }, [pathname, hash]);
  return <>
    <Header onHelp={showHelp} />
    {snapshot && !live && !connections && !center && <div className="source-banner">
      <span className={streaming ? "stream-on" : "stream-off"}>{streaming ? t("推送中", "Streaming") : t("轮询中", "Polling")}</span>
      <span>{snapshot.source === "public" ? t("外部行情 · 加密货币为 Binance 现货，其余为延迟参考或无报价", "Public data · Binance spot for crypto, delayed or unavailable elsewhere") :
        t("离线行情 · 可回放", "Offline · Replayable prices")}</span>
      <b>{t("仅模拟成交", "Simulated fills only")}</b>
    </div>}
    {(offline || (!connections && !live && !center && marketFailed) || walletFailed) &&
      <div className="offline" role="status">{offline
        ? t("当前离线，暂停提交。联网后将核对原请求。", "Offline. Submissions paused. Pending results will be checked on reconnect.")
        : t("同步中，暂时无法下单", "Syncing. Trading temporarily unavailable.")}
        {!offline && <button onClick={refresh}>{t("刷新", "Refresh")}</button>}</div>}
    <main><Outlet /></main>
    {!live && !center && <Footer onHelp={showHelp} />}
    <MobileDock />
    <NewMessage />
    {["/", "/login", "/register"].includes(pathname) && <FloatingHelp key={pathname} open={showHelp} />}
    <dialog ref={help} className="help-dialog" onClick={e => { if (e.target === help.current) help.current?.close(); }}>
      <div>
        <button className="dialog-close icon-button" aria-label={t("关闭", "Close")} onClick={() => help.current?.close()}><IconX size={19} /></button>
        <Link className="primary" to="/support" onClick={() => help.current?.close()}>
          <IconHeadset size={18} />{t("在线客服与工单", "Support & tickets")}
        </Link>
        <FAQ compact />
      </div>
    </dialog>
  </>;
}
