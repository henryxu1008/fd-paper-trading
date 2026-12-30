import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { currentQuote } from "./marketSnapshot";
import {
  IconBarrel, IconBrandAmazon, IconBrandAppleFilled, IconBrandTesla, IconBrandWindowsFilled,
  IconChartBarPopular, IconCoin, IconCoins, IconCpu, IconCurrencyDollarAustralian,
  IconCurrencyEuro, IconCurrencyPound, IconCurrencyYen, IconDropletFilled, IconFlame,
  IconPick, IconRefresh, IconStack2, IconStack3, IconStar, IconStarFilled, type Icon,
} from "@tabler/icons-react";
import ada from "cryptocurrency-icons/svg/color/ada.svg";
import avax from "cryptocurrency-icons/svg/color/avax.svg";
import bnb from "cryptocurrency-icons/svg/color/bnb.svg";
import btc from "cryptocurrency-icons/svg/color/btc.svg";
import doge from "cryptocurrency-icons/svg/color/doge.svg";
import eth from "cryptocurrency-icons/svg/color/eth.svg";
import link from "cryptocurrency-icons/svg/color/link.svg";
import ltc from "cryptocurrency-icons/svg/color/ltc.svg";
import sol from "cryptocurrency-icons/svg/color/sol.svg";
import xrp from "cryptocurrency-icons/svg/color/xrp.svg";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { useT } from "./language";
import brandMark from "./pwa/getkr.jpg";
import { fmt, pairName, signed, tone } from "./format";
import type { Market } from "./types";

const tokens: Record<string, string> = { ADA: ada, AVAX: avax, BNB: bnb, BTC: btc,
  DOGE: doge, ETH: eth, LINK: link, LTC: ltc, SOL: sol, XRP: xrp };
const symbols: Record<string, [Icon, string, string]> = {
  XAU: [IconStack3, "#87631b", "#ffda66"], XAG: [IconStack2, "#58616e", "#f3f6fa"],
  WTI: [IconBarrel, "#242b34", "#f6bc33"], BCO: [IconDropletFilled, "#1c654b", "#9cf0c5"],
  XG: [IconChartBarPopular, "#04756d", "#efde73"], HG: [IconPick, "#7d4329", "#ffbc7b"],
  XPT: [IconCoins, "#435961", "#e1ebec"], NG: [IconFlame, "#184ea1", "#b3dbff"],
  EUR: [IconCurrencyEuro, "#244490", "#ffde63"], GBP: [IconCurrencyPound, "#753d70", "#fae0ff"],
  USD: [IconCurrencyYen, "#8b2d47", "#fff"], AUD: [IconCurrencyDollarAustralian, "#15625d", "#fff"],
  AAPL: [IconBrandAppleFilled, "#ecf0f8", "#0d1013"], MSFT: [IconBrandWindowsFilled, "#2764aa", "#fff"],
  NVDA: [IconCpu, "#5b8115", "#fff"], TSLA: [IconBrandTesla, "#c52932", "#fff"],
  AMZN: [IconBrandAmazon, "#23334a", "#ffbd4c"],
};

export function AssetIcon({ market, size = 32 }: { market: Pick<Market, "base">; size?: number }) {
  const coin = tokens[market.base];
  const [SymbolIcon, background, color] = symbols[market.base] ?? [IconCoin, "#333c49", "#fff"];
  return coin ? <img className="asset-icon" width={size} height={size} src={coin} alt="" />
    : <span className="asset-icon" style={{ width: size, height: size, background, color }} aria-hidden>
      <SymbolIcon size={Math.round(size * 0.62)} stroke={2.2} />
    </span>;
}

export function Brand() {
  return <Link className="brand" to="/" aria-label="FD Paper">
    <img src={brandMark} width={32} height={32} alt="" /><span>FD Paper</span>
  </Link>;
}

export function Change({ market, full }: { market: Market; full?: boolean }) {
  if (!market.observed_at || market.change_pct == null) return <span className="change">—</span>;
  const absolute = full && market.change != null ? signed(market.change, market.precision) : "";
  return <span className={"change " + tone(market.change_pct)}>
    {absolute && absolute + " ("}{signed(market.change_pct)}%{absolute && ")"}
  </span>;
}

export function Quote({ market: m, currency = false }: { market: Market; currency?: boolean }) {
  const previous = useRef(m.price);
  const node = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const sign = Number(m.price) - Number(previous.current);
    previous.current = m.price;
    if (sign === 0 || !node.current?.animate || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const animation = node.current.animate([
      { backgroundColor: sign > 0 ? "#0ecb813d" : "#f6465d3d" }, { backgroundColor: "transparent" },
    ], { duration: 700, easing: "ease-out" });
    return () => animation.cancel();
  }, [m.price]);
  return <span ref={node} className="quote">{currency && m.quote + " "}{m.observed_at ? fmt(m.price, m.precision) : "—"}</span>;
}

export function Closed({ market }: { market: Market }) {
  const t = useT();
  return currentQuote(market) ? null : <span className="closed">{market.source === "waiting" ? t("连接中", "Waiting") :
    market.source === "unavailable" ? t("无报价", "Unavailable") :
      market.quality === "closed" || !market.source ? t("休市", "Closed") : t("暂停", "Paused")}</span>;
}

export const useFavorites = create<{
  list: string[];
  groups: { name: string; symbols: string[] }[];
  toggle: (symbol: string) => void;
  saveGroup: (name: string, symbols: string[], old?: string) => void;
  removeGroup: (name: string) => void;
}>()(persist(set => ({
  list: [], groups: [],
  toggle: symbol => set(({ list, groups }) => list.includes(symbol) ? {
    list: list.filter(item => item !== symbol),
    groups: groups.map(g => ({ ...g, symbols: g.symbols.filter(s => s !== symbol) })),
  } : { list: [...list, symbol] }),
  saveGroup: (name, symbols, old) => set(({ list, groups }) => ({
    list: [...new Set([...list, ...symbols])],
    groups: old ? groups.map(g => g.name === old ? { name, symbols } : g) : [...groups, { name, symbols }],
  })),
  removeGroup: name => set(({ groups }) => ({ groups: groups.filter(g => g.name !== name) })),
}), { name: "fd-exchange-favorites" }));

export function Star({ market }: { market: Market }) {
  const { list, toggle } = useFavorites();
  const t = useT();
  const liked = list.includes(market.symbol);
  return <button className="star icon-button" onClick={() => toggle(market.symbol)}
    aria-label={t("自选 ", "Favorite ") + pairName(market)} aria-pressed={liked}>
    {liked ? <IconStarFilled size={17} /> : <IconStar size={17} />}
  </button>;
}

export function Loading({ retry }: { retry?: () => void }) {
  const t = useT();
  return <div className="ex-loading" role="status">
    {retry ? <button className="outline" onClick={retry}><IconRefresh size={16} />
      {t("连接失败，重新加载", "Unable to connect. Retry")}</button> : t("加载中…", "Loading…")}
  </div>;
}

export function usePopover() {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: Event) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        root.current?.querySelector<HTMLElement>("input, button")?.focus();
      }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  return { open, setOpen, root };
}
