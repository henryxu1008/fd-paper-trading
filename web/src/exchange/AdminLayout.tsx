import { useEffect, useState, type ReactNode } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { IconUsers, IconArrowsExchange, IconChartCandle,
  IconHeadset, IconSpeakerphone, IconSettings, IconChevronDown, IconLogout, IconExternalLink,
  IconMenu2, IconX, IconChevronRight } from "@tabler/icons-react";
import { signOut } from "../api/client";
import { usePortal, type Portal } from "./portal";
import { useT } from "./language";
import { LanguageSelect } from "./LanguageSelect";
import { pages } from "./routes";
import { Protected } from "./Wallet";
import { Loading } from "./ui";
import { useTrial } from "./TrialProvider";
import { identityText } from "./locales/identityReview";
import { realFundingText } from "./locales/realFunding";
import { optionText } from "./locales/timedOptions";
import { TimedOptionSettings } from "./TimedOptions";
import type { Portfolio } from "./types";
import "./admin-layout.css";

export type Section = Extract<Portal["permissions"][number], "users" | "operations" | "analytics" | "audit" | "runtime">;
type User = Portfolio["user"];
type Content = (user: User, portal: Portal, section: Section, title: string) => ReactNode;
type Item = { title: string; to: string; section?: Section };
type Group = { label: string; icon: typeof IconUsers; items: Item[]; direct?: boolean };

const admin = pages.admin;
const tab = (key: string) => admin + "?tab=" + key;

function Console({user, portal, content}: {user: User; portal: Portal; content?: Content}) {
  const t = useT(), navigate = useNavigate(), location = useLocation();
  const trial = useTrial();
  const full = user.is_admin && portal.role === "admin";
  const allowed = (p: Portal["permissions"][number]) => portal.permissions.includes(p);
  const groups: Group[] = [];
  function group(label: string, icon: Group["icon"], items: (Item | false | undefined)[], direct = false) {
    const visible = items.filter((i): i is Item => !!i);
    if (visible.length) groups.push({label, icon, items: visible, direct});
  }
  const section = (key: Section, title: string) => allowed(key) && {title, section: key, to: tab(key)};
  group(t("用户管理","Users"), IconUsers, [
    section("users", t("用户列表","User list")),
    full && {title: identityText(t)("console"), to: pages.adminIdentity},
  ]);
  group(t("资金管理","Funding"), IconArrowsExchange, [
    full && {title: realFundingText(t)("title"), to: pages.adminRealFunding},
  ]);
  group(t("交易管理","Trading"), IconChartCandle, [
    full && trial && {title: optionText(t)("settings"), to: tab("options")},
  ]);
  group(t("运营管理","Operations"), IconSpeakerphone, [
    section("operations", t("活动与公告","Events and announcements")),
    section("analytics", t("经营分析","Business analytics")),
    allowed("moderation") && {title: t("社区举报","Community reports"), to: "/social?tab=reports"},
  ]);
  group(t("客服工作台","Support desk"), IconHeadset, [
    allowed("support") && {title: t("客服工作台","Support desk"), to: pages.support + "?staff=1"},
  ], true);
  group(t("系统管理","System"), IconSettings, [
    section("audit", t("操作审计","Audit log")),
    section("runtime", t("运行监控","Monitor")),
  ]);
  const items = groups.flatMap(g => g.items);
  const requested = new URLSearchParams(location.search).get("tab");
  const path = location.pathname.replace(/\/$/,"");
  const destination = content ? tab(requested ?? "") : path === pages.support ? pages.support + "?staff=1" : path;
  const active = items.find(i => i.to === destination)?.to ?? (content ? items.find(i => i.section)?.to : undefined);
  const [drawer,show]=useState(false);
  const [expanded,expand]=useState<Record<string,boolean>>({});
  const parent=groups.find(g=>g.items.some(i=>i.to===active));
  const current=parent?.items.find(i=>i.to===active);
  const groupKey=parent?.items[0].to;
  useEffect(()=>{
    show(false);
    if(groupKey)expand(prev=>({...prev,[groupKey]:true}));
  },[location.key,groupKey]);
  useEffect(()=>{
    if(!drawer)return;
    const escape=(e:KeyboardEvent)=>{if(e.key==="Escape")show(false);};
    window.addEventListener("keydown",escape);
    return ()=>window.removeEventListener("keydown",escape);
  },[drawer]);
  if (!portal.permissions.length || (!content && !current)) {
    return <p className="empty" role="alert">{t("仅管理员和获授权的工作人员可访问此页面。", "Administrator or staff access required.")}</p>;
  }
  const body = !content ? <Outlet/> : current?.section ? content(user, portal, current.section, current.title) :
    current?.to === tab("options") ? <div className="op-settings">
      <header className="gk-head"><h1>{current.title}</h1></header>
      <section className="gk-panel"><TimedOptionSettings/></section>
    </div> : <div className="gk-panel"><h1>{t("管理后台","Administration")}</h1>
      {items.map(item => <Link className="outline" aria-label={t("打开","Open")+" "+item.title} to={item.to} key={item.to}>{item.title}</Link>)}</div>;
  return <div className={"gk-admin"+(drawer?" gk-open":"")}>
    {drawer&&<button aria-label={t("关闭","Close")} className="gk-shade" onClick={()=>show(false)}/>}
    <aside className="gk-side">
      <div className="gk-logo"><Link to={admin}><svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
        <path fill="currentColor" d="M3 8 15 1l13 7-6 3.5-7-4L8.5 11v10l7 4 6-3.5V19H15v-5h13v11L15.5 32 3 25z"/></svg>GETKR</Link>
        <button className="gk-mobile" aria-label={t("关闭","Close")} onClick={()=>show(false)}><IconX/></button></div>
      <nav aria-label={t("管理后台","Administration")}>{groups.map(g=>{
        const Icon=g.icon,k=g.items[0].to,open=expanded[k] ?? true;
        const content=<><Icon size={20} stroke={1.7}/><span>{g.label}</span></>;
        return g.direct?<Link className="gk-group" key={k} aria-current={current?.to===k?"page":undefined} to={k}>{content}</Link>:
          <div key={k}><button className="gk-group" aria-expanded={open} data-active={g===parent} onClick={()=>expand(prev=>({...prev,[k]:!open}))}>
            {content}<IconChevronDown size={15}/></button>
            {open&&<div className="gk-sub">{g.items.map(i=><Link key={i.to} aria-current={i===current?"page":undefined} to={i.to}>{i.title}</Link>)}</div>}
          </div>;
      })}</nav>
      <Link className="gk-exit" to="/"><IconExternalLink size={17}/>{t("返回交易前台","Back to exchange")}</Link>
    </aside>
    <div className="gk-body">
      <header className="gk-top"><button className="gk-mobile" aria-expanded={drawer} aria-label={t("展开菜单","Menu")} onClick={()=>show(true)}><IconMenu2/></button>
        <div className="gk-crumb"><Link to={admin}>{t("管理后台","Administration")}</Link><IconChevronRight size={14}/>{current?.title}</div>
        {["localhost","127.0.0.1","[::1]"].includes(window.location.hostname)&&
          <span className="gk-mode"><IconSettings size={15}/>{t("本机后台","Local console")}</span>}
        <LanguageSelect/><button title={t("退出登录","Log out")} aria-label={t("退出登录","Log out")} onClick={()=>{signOut();navigate("/");}}><IconLogout size={19}/></button>
      </header>
      <main id="main-content" tabIndex={-1}>{body}</main>
    </div>
  </div>;
}

function Gate({user, content}: {user: User; content?: Content}) {
  const portal = usePortal(user.id);
  return portal.data ? <Console user={user} portal={portal.data} content={content}/> : <Loading retry={portal.retry}/>;
}

export default function AdminLayout({content}: {content?: Content}) {
  return <Protected>{({user}) => <Gate user={user} content={content}/>}</Protected>;
}
