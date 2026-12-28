import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useHotkeys } from "react-hotkeys-hook";
import { IconArrowUpRight, IconSearch, IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { findMarkets, pairName, routeFor } from "./format";
import { useT } from "./language";
import { activeProduct, findPages, type Directory } from "./navigationModel";
import { shortcutBlocked } from "./ticketDraft";
import { AssetIcon, usePopover } from "./ui";
import type { Market } from "./types";

type PairLabel = Pick<Market, "symbol" | "base" | "quote" | "name" | "name_zh">;

// The query key changes with product, interval and symbol. Keep the last
// public directory across that gap, never prices or an executable snapshot.
function usePairDirectory() {
  const markets = useExchange().snapshot?.markets;
  const previous = useRef<PairLabel[]>([]);
  useLayoutEffect(() => {
    if (markets) previous.current = markets.map(({ symbol, base, quote, name, name_zh }) =>
      ({ symbol, base, quote, name, name_zh }));
  }, [markets]);
  return markets ?? previous.current;
}

export function SiteSearch({ nav }: { nav: Directory }) {
  const t = useT();
  const markets = usePairDirectory();
  const { open, setOpen, root } = usePopover();
  const input = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [term, setTerm] = useState("");
  const [selected, select] = useState<string>();
  const navigate = useNavigate();
  const location = useLocation();
  const product = activeProduct(location.pathname) ?? "spot";
  const pages = open ? findPages(nav, term) : [];
  const pairs = open ? findMarkets(markets, term).slice(0, pages.length ? 5 : 8) : [];
  const choices = [
    ...pairs.map(m => ({
      id: "pair-" + m.symbol, to: routeFor(product, m.symbol),
      contents: <><AssetIcon market={m} size={21} /><b>{pairName(m)}</b><span>{t(m.name_zh, m.name)}</span></>,
    })),
    ...pages.map(entry => ({
      id: "function-" + encodeURIComponent(entry.to), to: entry.to,
      contents: <><IconArrowUpRight size={17} /><b>{t(...entry.label)}</b></>,
    })),
  ];
  const active = choices.find(item => item.id === selected) ?? choices[0];
  const show = () => setOpen(true);
  const close = () => {
    setOpen(false);
    input.current?.blur();
    trigger.current?.focus();
  };
  useLayoutEffect(() => {
    if (open) input.current?.focus();
    else { setTerm(""); select(undefined); }
  }, [open]);
  // BrowserRouter updates history before committing the next product.
  // A location-key effect would close a search opened during that transition.
  // Close at the initiating action instead (selection, outside click, Escape
  // or browser history), leaving a newer query intact across the commit.
  useEffect(() => {
    if (!open) return;
    const dismiss = () => setOpen(false);
    window.addEventListener("popstate", dismiss);
    return () => window.removeEventListener("popstate", dismiss);
  }, [open, setOpen]);
  useHotkeys("ctrl+k,meta+k", event => {
    if (shortcutBlocked(event)) return;
    event.preventDefault();
    show();
    root.current?.scrollIntoView?.({ block: "center" });
  });

  function target(to: string) {
    return activeProduct(to) && to === location.pathname ? location : to;
  }

  function group(title: string, items: typeof choices) {
    if (!items.length) return null;
    return <div role="group" aria-label={title}>
      <div className="search-heading" aria-hidden>{title}</div>
      {items.map(item => <Link to={target(item.to)} key={item.id}
        role="option" tabIndex={-1} aria-selected={item === active} id={item.id}
        onClick={close} onMouseEnter={() => select(item.id)}>{item.contents}</Link>)}
    </div>;
  }

  return <div className={"site-search" + (open ? " showing" : "")} ref={root}>
    <button ref={trigger} className="icon-button search-trigger" aria-label={t("搜索", "Search")}
      aria-expanded={open} onClick={show}>
      <IconSearch size={18} />
    </button>
    <div className="search-field">
      <IconSearch size={16} />
      <input ref={input} type="search" value={term} placeholder={t("搜索交易对或功能", "Pairs or tools")}
        aria-label={t("搜索交易对或功能", "Search pairs or tools")} role="combobox" aria-expanded={open}
        aria-keyshortcuts="Control+k Meta+k" aria-controls={open ? "pair-results" : undefined}
        aria-autocomplete="list" aria-activedescendant={active?.id}
        onChange={e => { setTerm(e.target.value); setOpen(true); select(undefined); }}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing) { e.stopPropagation(); return; }
          if (e.key === "Escape") { e.preventDefault(); close(); }
          if (e.key === "Enter" && active) {
            e.preventDefault();
            navigate(target(active.to));
            close();
          }
          if (active && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            const index = (choices.indexOf(active) + (e.key === "ArrowDown" ? 1 : -1) + choices.length) % choices.length;
            select(choices[index].id);
            document.getElementById(choices[index].id)?.scrollIntoView?.({ block: "nearest" });
          }
        }} />
      <kbd aria-hidden>Ctrl K</kbd>
      <button className="search-close" aria-label={t("收起搜索", "Close search")} onClick={close}><IconX size={16} /></button>
    </div>
    {open && <div className="dropdown results" role="listbox" id="pair-results">
      {!choices.length && <p>{t("暂无匹配的交易对或功能", "No matching pairs or tools")}</p>}
      {group(t("交易对", "Trading pairs"), choices.slice(0, pairs.length))}
      {group(term ? t("功能", "Tools") : t("常用功能", "Shortcuts"), choices.slice(pairs.length))}
    </div>}
  </div>;
}
