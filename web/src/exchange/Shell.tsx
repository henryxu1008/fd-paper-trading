import { useEffect, useMemo, useRef, useState } from "react";
import { Link, Outlet, useLocation, useMatch } from "react-router-dom";
import { IconChevronDown, IconHeadset, IconMessageCircleFilled, IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { pairName } from "./format";
import { htmlLang, useLanguage, useT } from "./language";
import { mobileText } from "./locales/mobile";
import { LanguageSelect } from "./LanguageSelect";
import { Bell, MainNavigation, MobileDock, NewMessage, Profile } from "./Navigation";
import { directory, routeTitle } from "./navigationModel";
import { SiteSearch } from "./SiteSearch";
import { Brand, Change, Closed, Quote } from "./ui";
import { QuoteFeed } from "./QuoteFeed";
import { FAQ } from "./help";
import { usePortal } from "./portal";
import { useKeyboardViewport } from "./useKeyboardViewport";
import { useNativeNavigation } from "./nativeNavigation";
import { pages, tradeSymbol } from "./routes";
import { usePublicSignup, useTrial } from "./TrialProvider";
import { trialText } from "./locales/trial";
import { modeText } from "./locales/tradingMode";

export function TradingMode({ local, live }: { local: boolean; live: boolean }) {
  const t = useT(), w = modeText(t);
  const menu = useRef<HTMLDetailsElement>(null);
  const { pathname } = useLocation();
  useEffect(() => { if (menu.current) menu.current.open = false; }, [pathname]);
  return <details ref={menu} className="trading-mode" onKeyDown={event => {
    if (event.key === "Escape" && menu.current?.open) {
      menu.current.open = false;
      menu.current.querySelector("summary")?.focus();
    }
  }}>
    <summary className="outline" aria-label={w("label") + " · " + w(live ? "real" : "demo")}>
      {w(live ? "real" : "demo")}<IconChevronDown size={14} aria-hidden="true" />
    </summary>
    <div className="trading-mode-menu panel">
      {live ? <Link to="/trade/BTCUSDT">{w("demo")}</Link> : <strong aria-current="true">{w("demo")}</strong>}
      {live ? <strong aria-current="true">{w("real")}</strong> : local ? <Link to={pages.venues}>{w("real")}</Link> :
        <button type="button" disabled>{w("real")} <small>{w("unavailable")}</small></button>}
      {!live && <p>{w("scope")}</p>}
    </div>
  </details>;
}

function Header({ onHelp }: { onHelp: () => void }) {
  const t = useT();
  const { signedIn, portfolio } = useExchange();
  const user = signedIn ? portfolio?.user : undefined;
  const portal = usePortal(user?.id);
  const canManage = !!user && (user.is_admin || portal.permissions.length > 0);
  const { pathname, search, hash } = useLocation();
  const symbol = tradeSymbol(pathname);
  const trial = useTrial();
  const publicSignup = usePublicSignup();
  const isAdmin = !!user?.is_admin;
  const nav = useMemo(() => directory(symbol, signedIn, canManage, trial === false, isAdmin), [symbol, signedIn, canManage, trial, isAdmin]);
  const from = ["/login", "/register", "/recover"].includes(pathname) ? "/" : pathname + search + hash;
  return <header className={"site-header" + (signedIn ? " authenticated" : publicSignup ? " public-entry" : "")}>
    <Brand />
    <MainNavigation nav={nav} notices={portal.data?.announcements.length ?? 0} />
    <SiteSearch nav={nav} />
    <div className="header-right">
      <TradingMode local={trial === false} live={trial === false && pathname === pages.venues} />
      <button className="outline help-trigger" onClick={onHelp} aria-label={t("帮助中心", "Help center")}>
        <IconHeadset size={17} /><span>{t("帮助中心", "Help")}</span>
      </button>
      <LanguageSelect />
      {signedIn ? <>
        <Link className="primary wallet-link" to="/wallet">{t("我的钱包", "Wallet")}</Link>
        <Bell />
        <Profile nav={nav} email={user?.email} />
      </> : <>
        <Link className="outline" to="/login" state={{ from }}>{t("登录", "Log in")}</Link>
        <Link className="primary register-link" to="/register" state={{ from }}>
          {trial && !publicSignup ? trialText(t)("signup") : t("注册", "Sign up")}
        </Link>
      </>}
    </div>
  </header>;
}

export function Ticker({ product = "futures" }: { product?: "trade" | "futures" }) {
  const { snapshot, stale } = useExchange();
  return <div className="ticker">
    {snapshot?.rules.tickers.map(symbol => {
      const m = snapshot.markets.find(m => m.symbol === symbol);
      return m && <Link key={symbol} to={"/" + product + "/" + symbol}>
        <span>{pairName(m)}{product === "futures" && <Closed market={m} />}</span>
        {snapshot.source === "trial_quotes" && <QuoteFeed market={m} stale={stale} compact />}
        <strong><Quote market={m} /></strong><Change market={m} />
      </Link>;
    })}
  </div>;
}

function Footer({ onHelp }: { onHelp: () => void }) {
  const t = useT();
  const local = useTrial() === false;
  return <footer className="site-footer">
    <div className="footer-columns">
      <div><Brand /><p>{t("多市场交易工作台", "Multi-market trading workspace")}</p>
      </div>
      <section><h4>{t("探索", "Explore")}</h4>
        <Link to="/markets">{t("行情", "Markets")}</Link>
        <Link to="/futures/XAUUSD">{t("合约交易", "Futures")}</Link>
        <Link to="/options/XAUUSD">{t("期权", "Options")}</Link>
        <Link to="/trade/BTCUSDT">{t("现货交易", "Spot")}</Link>
        <Link to="/copy-trading">{t("跟单交易", "Copy trading")}</Link>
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
        {local && <a href="/classic/">{t("经典工作台", "Classic workspace")}</a>}
      </section>
      <section><h4>{t("支持", "Support")}</h4>
        <Link to="/support">{t("在线客服", "Support")}</Link>
        <button onClick={onHelp}>{t("帮助中心", "Help center")}</button>
        <Link to="/#faq">{t("常见问题", "FAQ")}</Link>
        <a href="/third-party/lightweight-charts-4.2.3/NOTICE">TradingView</a>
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
  useNativeNavigation();
  useKeyboardViewport();
  const t = useT();
  const { lang } = useLanguage();
  const { marketFailed, walletFailed, refresh, snapshot, streaming, offline, checking } = useExchange();
  const connections = useMatch(pages.connections);
  const live = !!useMatch(pages.venues);
  const center = !!useMatch(pages.orderCenter);
  const compact = !!useMatch(pages.quick + "/*");
  const { pathname, hash } = useLocation();
  const help = useRef<HTMLDialogElement>(null);
  const showHelp = () => help.current?.showModal();
  useEffect(() => {
    document.documentElement.lang = htmlLang(lang);
    const title = routeTitle(pathname, t);
    document.title = title ? title + " · FD Paper" : t("FD Paper · 多市场交易工作台", "FD Paper · Multi-market workspace");
  }, [lang, t, pathname]);
  useEffect(() => {
    if (hash) {
      requestAnimationFrame(() => document.getElementById(hash.slice(1))?.scrollIntoView());
    } else {
      window.scrollTo(0, 0);
    }
    help.current?.close();
  }, [pathname, hash]);
  return <>
    <a className="skip-main" href="#main-content" onClick={event => {
      event.preventDefault();
      document.getElementById("main-content")?.focus();
    }}>{mobileText(t)("skip")}</a>
    <Header onHelp={showHelp} />
    {snapshot && snapshot.source !== "trial_quotes" && !live && !connections && !center && <div className="source-banner">
      <span className={streaming ? "stream-on" : "stream-off"}>{streaming ? t("推送中", "Streaming") : t("轮询中", "Polling")}</span>
      <span>{snapshot.source === "public" ? t("外部行情 · 加密货币为 Binance 现货，其余为延迟参考或无报价", "Public data · Binance spot for crypto, delayed or unavailable elsewhere") :
        t("离线行情 · 可回放", "Offline · Replayable prices")}</span>
    </div>}
    {!(offline && checking) && (offline || (!connections && !live && !center && marketFailed) || walletFailed) &&
      <div className="offline" role="status">{offline
        ? t("当前离线，暂停提交。联网后将核对原请求。", "Offline. Submissions paused. Pending results will be checked on reconnect.")
        : walletFailed && marketFailed ? t("行情和账户同步中，暂停下单。", "Refreshing prices and account. Orders paused.")
        : walletFailed ? t("账户尚未同步，请刷新后核对余额和持仓。", "Account out of sync. Refresh and check balances and positions.")
        : t("行情尚未同步，暂停下单。已有挂单仍可撤销。", "Prices out of sync. New orders paused. You can still cancel open orders.")}
        {!offline && <button onClick={refresh}>{t("刷新", "Refresh")}</button>}</div>}
    <main id="main-content" tabIndex={-1}><Outlet /></main>
    {!live && !center && !compact && <Footer onHelp={showHelp} />}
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
