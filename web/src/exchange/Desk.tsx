import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import Split from "split-grid";
import { useHotkeys } from "react-hotkeys-hook";
import { IconLayoutGrid, IconLayoutColumns, IconSquare, IconAdjustmentsHorizontal, IconKeyboard, IconArrowUpRight, IconFolders, IconTrash } from "@tabler/icons-react";
import { api } from "../api/client";
import { Dialog } from "./Dialog";
import { productLabel, useT } from "./language";
import { initial, usePreferences, validName, maxWorkspaces } from "./workspaceStore";
import { workspaceText } from "./locales/workspace";
import { shortcutBlocked } from "./ticketDraft";
import "./workspaces.css";
import { useFavorites, Change, Loading, Quote } from "./ui";
import { pairName, routeFor } from "./format";
import type { Detail, Market, Product, Snapshot } from "./types";
import type { ChartGroup } from "./ChartPane";
import TradingChart from "./TradingChart";

type Context = {
  owner?: string; product: Product; markets: Market[]; timeframe: Detail["timeframe"];
  paper: boolean; onRestore: () => void;
};

export function useDesk(market: Market, tab: (v: "markets" | "chart" | "order") => void, context: Context) {
  const preferences = usePreferences(context.owner);
  const { current, patch } = preferences;
  const { left, right, rail, count } = current;
  const grid = useRef<HTMLDivElement>(null);
  const [dialog, setDialog] = useState<"keys" | "layout" | "workspace">();
  const panels = (next: number) => {
    patch({ count: next, ...(next > 1 ? { rail: false } : {}) });
    tab("chart");
  };
  useHotkeys("shift+k,shift+o,shift+m,shift+f,shift+l,shift+h", event => {
    if (shortcutBlocked(event)) return;
    switch (event.code) {
      case "KeyK": panels(count === 1 ? 2 : count === 2 ? 4 : 1); break;
      case "KeyO":
        tab("order");
        requestAnimationFrame(() => document.getElementById("order")?.scrollIntoView({ block: "nearest" }));
        break;
      case "KeyM": tab("markets"); patch({ rail: true }); break;
      case "KeyF": useFavorites.getState().toggle(market.symbol); break;
      case "KeyL": setDialog("layout"); break;
      case "KeyH": setDialog("keys"); break;
    }
  });

  useEffect(() => {
    const el = grid.current;
    if (!el || !window.matchMedia || !rail) return;
    const desktop = window.matchMedia("(min-width: 1331px)");
    let split: ReturnType<typeof Split> | undefined;
    function attach() {
      if (!el) return;
      split?.destroy();
      el.style.removeProperty("grid-template-columns");
      if (!desktop.matches) return;
      const options = el.closest(".options");
      const l = Math.min(390, Math.max(252, left || 320));
      const r = Math.min(434, Math.max(288, right || (options ? 380 : 300)));
      el.style.gridTemplateColumns = l + "px 14px 1fr 14px " + r + "px";
      split = Split({
        columnGutters: [{ track: 1, element: el.querySelector<HTMLElement>(".market-divider")! },
          { track: 3, element: el.querySelector<HTMLElement>(".ticket-divider")! }],
        columnMinSizes: { 0: 252, 2: 444, 4: 288 },
        writeStyle: (node, _prop, value) => {
          const widths = value.split(" ");
          node.style.gridTemplateColumns = Math.min(390, parseFloat(widths[0])) + "px 14px 1fr 14px " +
            Math.min(434, parseFloat(widths[4])) + "px";
        },
        onDragEnd: () => {
          const widths = el.style.gridTemplateColumns.split(" ");
          patch({ left: parseFloat(widths[0]), right: parseFloat(widths[4]) });
        },
      });
    }
    attach();
    desktop.addEventListener("change", attach);
    return () => { split?.destroy(); desktop.removeEventListener("change", attach); el.style.removeProperty("grid-template-columns"); };
  }, [left, right, rail, patch]);
  return { ...current, ...preferences, grid, panels, dialog, setDialog, context, symbol: market.symbol };
}

type Desk = ReturnType<typeof useDesk>;

function Workspaces({ desk }: { desk: Desk }) {
  const t = useT(), w = workspaceText(t);
  const navigate = useNavigate();
  const { saved, replace, symbol, current, context: { product, timeframe, markets, onRestore } } = desk;
  const [text, setText] = useState("");
  const name = text.trim();
  const update = saved.some(row => row.name === name);
  const full = !update && saved.length >= maxWorkspaces;
  return <div className="workspace-presets">
    <p>{w("scope")}</p>
    <form onSubmit={event => {
      event.preventDefault();
      if (!validName(name) || full) return;
      replace([{ name, symbol, product, timeframe, layout: current }, ...saved.filter(row => row.name !== name)]);
      setText("");
    }}>
      <label>{w("name")}<input value={text} maxLength={24} onChange={e => setText(e.target.value)} /></label>
      <button className="primary" disabled={!validName(name) || full}>{w(update ? "update" : "add")}</button>
    </form>
    {full && <p>{w("full")}</p>}
    {desk.failed() && <p role="alert">{w("storage")}</p>}
    {saved.map(row => {
      const present = markets.some(m => m.symbol === row.symbol && m.source !== "unavailable");
      return <div className="workspace-preset" key={row.name}>
        <div><strong>{row.name}</strong>
          <small>{row.symbol} · {t(...productLabel[row.product])} · {row.timeframe} · ×{row.layout.count}</small>
          {!present && <small>{w("gone")}</small>}
        </div>
        <button type="button" className="outline" disabled={!present} aria-label={w("restore") + " " + row.name}
          onClick={() => {
            onRestore();
            desk.patch(row.layout);
            desk.setDialog(undefined);
            navigate(routeFor(row.product, row.symbol) + "?tf=" + row.timeframe);
          }}>{w("restore")}</button>
        <button type="button" aria-label={w("remove") + " " + row.name}
          onClick={() => replace(saved.filter(p => p.name !== row.name))}><IconTrash size={16} /></button>
      </div>;
    })}
  </div>;
}

export function TerminalTools({ desk, options }: { desk: Desk; options: boolean }) {
  const t = useT();
  const w = workspaceText(t);
  const keys = t("终端快捷键", "Terminal shortcuts");
  const layout = t("自定义布局", "Customize layout");
  const close = () => desk.setDialog(undefined);
  const markets = t("市场侧栏", "Market sidebar");
  const shortcuts = [
    ["K", t("切换图表数量", "Cycle chart count")], ["M", t("显示市场列表", "Show markets")],
    ["O", t("定位下单面板", "Go to order panel")], ["F", t("加入或移出自选", "Toggle favorite")],
    ["L", layout], ["H", keys],
    ...(desk.context.owner && desk.context.paper ? [
      ...(!options ? [["B", w("bid")], ["A", w("ask")]] : []), ["P", w("preview")],
    ] : []),
  ];
  return <div className="terminal-tools">
    <div>
      {[IconSquare, IconLayoutColumns, IconLayoutGrid].map((Icon, i) => {
        const count = 2 ** i;
        const label = [t("单图", "Single chart"), t("双图联动", "Two linked charts"), t("四图联动", "Four linked charts")][i];
        return <button type="button" key={label} aria-pressed={count === desk.count} onClick={() => desk.panels(count)}
          title={label} aria-label={label}><Icon size={16}/>{count}</button>;
      })}
    </div>
    {desk.count > 1 && <small>{t("周期与缩放联动", "Linked interval and zoom")}</small>}
    {desk.context.owner && <button type="button" className="workspace-open" onClick={() => desk.setDialog("workspace")}>
      <IconFolders size={16} />{w("title")}
    </button>}
    <div className="desktop-prefs">
      <button title={keys} aria-label={keys} onClick={() => desk.setDialog("keys")}><IconKeyboard size={18}/></button>
      <button title={layout} aria-label={layout} onClick={() => desk.setDialog("layout")}><IconAdjustmentsHorizontal size={17}/>{t("布局", "Layout")}</button>
    </div>
    {desk.dialog === "workspace" && desk.context.owner && <Dialog title={w("title")} close={close}>
      <Workspaces key={desk.context.owner} desk={desk} />
    </Dialog>}
    {desk.dialog && desk.dialog !== "workspace" && <Dialog title={desk.dialog === "keys" ? keys : layout} close={close}>
      <div className="desk-prefs">
        {desk.dialog === "keys" ? shortcuts.map(([key, label]) => <div key={key}>{label}<kbd>Shift + {key}</kbd></div>) : <>
          <label>{markets}<input type="checkbox" checked={desk.rail} onChange={e => desk.patch({ rail: e.target.checked })} /></label>
          {!options && <label>{t("盘口与最新成交", "Book and recent trades")}<input type="checkbox" checked={desk.tape}
            onChange={e => desk.patch({ tape: e.target.checked })} /></label>}
          <p>{t("大屏上拖动面板间的分隔线可调整列宽。布局保存在本浏览器。", "Drag dividers on wide screens to resize panels. Layout is saved in this browser.")}</p>
          <button className="outline" onClick={() => { desk.patch(initial); close(); }}>{t("恢复默认布局", "Reset layout")}</button>
        </>}
      </div>
    </Dialog>}
  </div>;
}

function PeerChart({ market, timeframe, group }: { market: Market; timeframe: Detail["timeframe"]; group: ChartGroup }) {
  const t = useT();
  const symbol = market.symbol;
  const query = useQuery({
    queryKey: ["exchange", "markets", symbol, timeframe], refetchInterval: 3000, gcTime: 60000,
    queryFn: async ({ signal }) => (await api.get<Snapshot>("/exchange/markets", {
      signal, params: { symbol, timeframe }, timeout: 9000,
    })).data,
  });
  const detail = query.data?.detail;
  if (query.isError || !detail) return <Loading retry={query.isError ? () => void query.refetch() : undefined} />;
  if (!detail.candles.length) return <p className="empty">{t("暂无行情", "No market data")}</p>;
  return <TradingChart compact market={market} detail={detail} group={group} />;
}

export function Comparison({ desk, markets, detail, group, product }: {
  desk: Desk; markets: Market[]; detail: Detail; group: ChartGroup; product: Product;
}) {
  const t = useT();
  const available = markets.filter(m => m.symbol !== detail.symbol && m.source !== "unavailable");
  const peers: Market[] = [];
  for (let i = 0; i < desk.count - 1; i++) {
    const free = available.filter(m => !peers.includes(m));
    const next = free.find(m => m.symbol === desk.peers[i]) ?? free.find(m => m.category === "crypto") ?? free[0];
    if (next) peers.push(next);
  }
  return <>{peers.map((m, i) => <section key={i} className="compare-chart">
    <header>
      <select aria-label={t("对比交易对", "Compare market") + " " + (i + 1)} value={m.symbol}
        onChange={e => desk.patch({ peers: peers.map((p, j) => j === i ? e.target.value : p.symbol) })}>
        {available.filter(p => p === m || !peers.includes(p)).map(p =>
          <option key={p.symbol} value={p.symbol}>{pairName(p)}</option>)}
      </select>
      <Quote market={m}/><Change market={m}/>
      <Link aria-label={t("打开交易对", "Open market") + " " + m.symbol} to={routeFor(product, m.symbol) + "?tf=" + detail.timeframe}>
        <IconArrowUpRight size={17}/>
      </Link>
    </header>
    <PeerChart key={m.symbol} market={m} timeframe={detail.timeframe} group={group}/>
  </section>)}</>;
}
