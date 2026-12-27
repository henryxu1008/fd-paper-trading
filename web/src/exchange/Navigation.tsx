import { useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { IconBell, IconChartCandle, IconHome, IconTrendingUp, IconWallet, IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { notifyDevice } from "./device";
import { useT } from "./language";
import { messageTitle, showPriceAlerts } from "./messageFormat";
import { useMedia } from "./useMedia";
import type { Arrival } from "./types";
import { useAuth } from "../store/auth";

function Badge() {
  const { portfolio } = useExchange();
  const unread = portfolio?.inbox?.unread ?? 0;
  return unread ? <b className="inbox-count">{unread > 99 ? "99+" : unread}</b> : null;
}

export function Bell() {
  const t = useT();
  return <NavLink to="/messages" className="icon-button inbox-bell" title={t("消息中心", "Messages")}>
    <IconBell size={21} /><span className="sr-only">{t("消息中心", "Messages")}</span><Badge />
  </NavLink>;
}

export function MobileDock() {
  const t = useT();
  const { pathname, search, hash } = useLocation();
  const trading = /^\/(trade|futures|options)\//.test(pathname);
  if (["/login", "/register", "/recover"].includes(pathname)) return null;
  return <nav className="mobile-dock" aria-label={t("快捷导航", "Quick navigation")}>
    <NavLink to="/"><IconHome />{t("首页", "Home")}</NavLink>
    <NavLink to="/markets"><IconTrendingUp />{t("行情", "Markets")}</NavLink>
    <NavLink to={trading ? { pathname, search, hash } : "/trade/BTCUSDT"}><IconChartCandle />{t("交易", "Trade")}</NavLink>
    <NavLink to="/messages"><IconBell />{t("消息", "Inbox")}<Badge /></NavLink>
    <NavLink to="/wallet"><IconWallet />{t("钱包", "Wallet")}</NavLink>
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
