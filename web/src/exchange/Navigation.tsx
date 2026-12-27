import { useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { IconBell, IconChartCandle, IconChevronDown, IconHome, IconLogout, IconTrendingUp,
  IconUserCircle, IconWallet, IconX } from "@tabler/icons-react";
import { signOut } from "../api/client";
import { useExchange } from "./data";
import { notifyDevice } from "./device";
import { useT } from "./language";
import { messageTitle, showPriceAlerts } from "./messageFormat";
import { useMedia } from "./useMedia";
import type { Arrival } from "./types";
import { useAuth } from "../store/auth";
import { activeProduct, type Destination, type Directory, type LinkGroup } from "./navigationModel";
import { pages, products } from "./routes";
import { usePopover } from "./ui";
import "./navigation.css";

export function useNavigationPopover() {
  const popover = usePopover();
  const { setOpen } = popover;
  const { key } = useLocation();
  useEffect(() => { setOpen(false); }, [key, setOpen]);
  return popover;
}

function Groups({ groups, notices = 0 }: { groups: LinkGroup[]; notices?: number }) {
  const t = useT();
  return <div className="nav-groups">
    {groups.map(group => <section key={group.title[0]}>
      <h4>{t(...group.title)}</h4>
      {group.links.map(item => <Link key={item.to} to={item.to} className={item.to === pages.venues ? "down" : undefined}>
        {t(...item.label)}
        {item.to === pages.activities && notices > 0 && <small>{t("公告", "Notices")} · {notices}</small>}
      </Link>)}
    </section>)}
  </div>;
}

function PrimaryLink({ item }: { item: Destination }) {
  const t = useT();
  const location = useLocation();
  const product = activeProduct(item.to);
  // Re-selecting the current product must preserve the side, interval and ticket anchor.
  const same = product && activeProduct(location.pathname) === product;
  return <NavLink to={same ? location : item.to}>{t(...item.label)}</NavLink>;
}

export function MainNavigation({ nav, notices }: { nav: Directory; notices: number }) {
  const t = useT();
  const { open, setOpen, root } = useNavigationPopover();
  return <nav aria-label={t("主要导航", "Main navigation")}>
    {nav.primary.map(item => <PrimaryLink key={item.to} item={item} />)}
    <div className="more" ref={root}>
      <button type="button" aria-expanded={open} aria-controls={open ? "all-tools" : undefined} onClick={() => setOpen(!open)}>
        {t("更多", "More")}<IconChevronDown size={13} />
      </button>
      {open && <div className="dropdown tool-directory" id="all-tools" onClick={() => setOpen(false)}>
        <Groups groups={nav.more} notices={notices} />
        <div className="nav-utilities">
          <Link to={nav.buy.to}>{t(...nav.buy.label)}</Link>
          <Link to={pages.wallet}>{t("我的钱包", "Wallet")}</Link>
          <Link to={pages.account}>{t("账户中心", "Account")}</Link>
          <a href="/classic/">{t("经典工作台", "Classic workspace")}</a>
        </div>
      </div>}
    </div>
  </nav>;
}

export function Profile({ nav, email }: { nav: Directory; email?: string }) {
  const t = useT();
  const { open, setOpen, root } = useNavigationPopover();
  const navigate = useNavigate();
  return <div className="user-menu" ref={root}>
    <button className="outline" aria-expanded={open} aria-label={t("账户菜单", "Profile menu")} onClick={() => setOpen(!open)}>
      <IconUserCircle size={20} /><IconChevronDown size={13} />
    </button>
    {open && <div className="dropdown" onClick={() => setOpen(false)}>
      {email && <p>{email}</p>}
      <Groups groups={nav.profile} />
      <button onClick={() => { signOut(); navigate("/"); }}><IconLogout size={16} />{t("退出登录", "Log out")}</button>
    </div>}
  </div>;
}

function Badge() {
  const { portfolio } = useExchange();
  const unread = portfolio?.inbox?.unread ?? 0;
  return unread ? <b className="inbox-count">{unread > 99 ? "99+" : unread}</b> : null;
}

export function Bell() {
  const t = useT();
  return <NavLink to={pages.messages} className="icon-button inbox-bell" title={t("消息中心", "Messages")}>
    <IconBell size={21} /><span className="sr-only">{t("消息中心", "Messages")}</span><Badge />
  </NavLink>;
}

export function MobileDock() {
  const t = useT();
  const { pathname, search, hash } = useLocation();
  const trading = activeProduct(pathname);
  if (["/login", "/register", "/recover"].includes(pathname)) return null;
  return <nav className="mobile-dock" aria-label={t("快捷导航", "Quick navigation")}>
    <NavLink to="/"><IconHome />{t("首页", "Home")}</NavLink>
    <NavLink to={pages.markets}><IconTrendingUp />{t("行情", "Markets")}</NavLink>
    <NavLink to={trading ? { pathname, search, hash } : products.spot + "/BTCUSDT"}><IconChartCandle />{t("交易", "Trade")}</NavLink>
    <NavLink to={pages.messages}><IconBell />{t("消息", "Inbox")}<Badge /></NavLink>
    <NavLink to={pages.wallet}><IconWallet />{t("钱包", "Wallet")}</NavLink>
  </nav>;
}

// Announce a new arrival once per open session. A reconnect with an unchanged
// cursor, or another user's first portfolio, must not repeat old messages.
export function NewMessage() {
  const { portfolio } = useExchange();
  const { pathname, search } = useLocation();
  const compact = useMedia("(max-width: 760px)");
  const visible = pathname === "/messages" && !(compact && showPriceAlerts(new URLSearchParams(search)));
  const t = useT();
  const owner = portfolio?.user.id;
  const inbox = portfolio?.inbox;
  const seen = useRef<{ owner: string; id: number; arrival?: number }>();
  const [item, setItem] = useState<Arrival>();
  useEffect(() => {
    const prev = seen.current;
    const arrival = inbox?.arrival;
    const same = owner && prev?.owner === owner;
    // Advance past muted and already-read messages too, even across reconnects.
    seen.current = owner && inbox ? { owner, id: Math.max(same ? prev.id : 0, inbox.latest_id),
      arrival: visible ? undefined : arrival?.id } : undefined;
    if (!same || !arrival || !inbox?.unread || visible) setItem(undefined);
    else if (arrival.id > prev.id) {
      setItem(arrival);
      const token = useAuth.getState().token;
      void notifyDevice(owner, t, { id: arrival.id, valid: () => Boolean(token && useAuth.getState().token === token
        && seen.current?.owner === owner && seen.current.arrival === arrival.id) });
    }
  }, [owner, inbox, visible, t]);
  useEffect(() => () => { seen.current = undefined; }, []);
  useEffect(() => {
    if (!item) return;
    const timer = window.setTimeout(() => setItem(undefined), 5200);
    return () => window.clearTimeout(timer);
  }, [item]);
  if (!item?.kind || !owner || seen.current?.owner !== owner || item.id !== inbox?.arrival?.id || visible) return null;
  return <div className="arrival" role="status">
    <Link to="/messages"><IconBell size={17} />{item.symbol} · {messageTitle(item.kind, t, item.origin ?? undefined)}</Link>
    <button aria-label={t("关闭", "Close")} onClick={() => setItem(undefined)}><IconX size={16} /></button>
  </div>;
}
