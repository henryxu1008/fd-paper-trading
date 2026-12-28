import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { IconChevronLeft, IconChevronRight, IconDownload, IconEdit, IconRestore } from "@tabler/icons-react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { downloadBlob, exportError } from "./CsvButton";
import { useExchange } from "./data";
import { fmt, pairName, utc } from "./format";
import { emotions, JournalDialog, validJournalTag, type Change, type Emotion, type JournalItem } from "./JournalEntry";
import { productLabel, sideLabel, useT } from "./language";
import { journalText } from "./locales/journal";
import { net, statusLabel } from "./TradeReport";
import type { Portfolio } from "./types";
import { Loading } from "./ui";
import { Pair, Protected, Table } from "./Wallet";

type Stats = { count: number; settled: number; avg_rating: string | null; realized_pnl: string | null };
type Page = {
  items: JournalItem[]; before: number | null; summary: Stats;
  by_tag: (Stats & { tag: string })[];
  by_emotion: (Stats & { emotion: Emotion })[];
};
const blank = { symbol: "", product: "", emotion: "", q: "", tag: "" };
type Filters = typeof blank;
const params = (filters: Filters) => Object.fromEntries(Object.entries(filters).filter(([, value]) => value));

function FiltersPanel({ initial, apply, canExport }: {
  initial: Filters; apply: (filters: Filters) => void; canExport: boolean;
}) {
  const t = useT(), w = journalText(t);
  const { snapshot } = useExchange();
  const [draft, setDraft] = useState(initial);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState("");
  const changed = (Object.keys(draft) as (keyof Filters)[]).some(key => initial[key] !== draft[key]);
  function update(key: keyof Filters, value: string) {
    setError("");
    setDraft(prev => ({ ...prev, [key]: value }));
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    const next = { ...draft, q: draft.q.trim(), tag: draft.tag.normalize("NFKC").trim() };
    if ((next.tag && !validJournalTag(next.tag)) || Array.from(next.q).length > 80) return setError(w("filterError"));
    setError("");
    setDraft(next);
    apply(next);
  }
  async function download() {
    const token = useAuth.getState().token;
    setError("");
    setDownloading(true);
    try {
      // Search text and tags stay out of URLs and access logs, including on download.
      const csv = await api.post<Blob>("/exchange/journal/export", params(initial), {
        responseType: "blob", timeout: 30000,
      });
      if (token === useAuth.getState().token) downloadBlob(csv.data, "journal.csv");
    } catch (err) {
      setError(isAxiosError(err) && err.response?.status === 422 ? w("limit") : exportError(err, t));
    } finally { setDownloading(false); }
  }
  return <form className="panel report-controls" onSubmit={submit} autoComplete="off">
    <div className="report-filters">
      <label>{t("交易对筛选", "Market filter")}
        <select value={draft.symbol} onChange={e => update("symbol", e.target.value)}>
          <option value="">{t("全部交易对", "All markets")}</option>
          {snapshot?.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
        </select>
      </label>
      <label>{t("交易产品", "Product")}
        <select value={draft.product} onChange={e => update("product", e.target.value)}>
          <option value="">{t("全部产品", "All products")}</option>
          {Object.entries(productLabel).map(([key, words]) => <option key={key} value={key}>{t(...words)}</option>)}
        </select>
      </label>
      <label>{w("emotion")}
        <select value={draft.emotion} onChange={e => update("emotion", e.target.value)}>
          <option value="">{w("allEmotions")}</option>
          {emotions.map(mood => <option key={mood} value={mood}>{w(mood)}</option>)}
        </select>
      </label>
      <label>{w("tag")}<input value={draft.tag} spellCheck={false} onChange={e => update("tag", e.target.value)} /></label>
      <label>{w("q")}<input type="search" value={draft.q} spellCheck={false} onChange={e => update("q", e.target.value)} /></label>
    </div>
    <div className="report-actions">
      <p>{changed ? w("pending") : w("intro")}</p>
      <button type="button" disabled={downloading} onClick={() => { setDraft(blank); apply(blank); setError(""); }}>
        <IconRestore size={16} />{t("重置筛选", "Reset filters")}</button>
      <button className="outline" type="button" disabled={changed || downloading || !canExport} onClick={() => void download()}>
        <IconDownload size={16} />{t("导出 CSV", "Export CSV")}</button>
      <button className="primary" disabled={downloading}>{w("apply")}</button>
    </div>
    {error && <p role="alert" className="down">{error}</p>}
  </form>;
}

function Breakdown({ data }: { data: Page }) {
  const t = useT(), w = journalText(t);
  const [tags, setTags] = useState(false);
  const [more, setMore] = useState(false);
  const rows = tags ? data.by_tag : data.by_emotion;
  return <section className="panel journal-breakdown">
    <h2>{w("stats")}</h2>
    <div className="journal-segments">
      <button aria-pressed={!tags} onClick={() => setTags(false)}>{w("byEmotion")}</button>
      <button aria-pressed={tags} onClick={() => setTags(true)}>{w(data.by_tag.length === 30 ? "top" : "byTag")}</button>
    </div>
    <Table columns={[w(tags ? "tags" : "emotion"), w("count"), w("avg"), t("已实现净损益", "Net realized P&L")]}
      rows={rows.slice(0, more ? rows.length : 6).map(row => ({
        key: "tag" in row ? row.tag : row.emotion,
        cells: ["tag" in row ? row.tag : w(row.emotion), row.count, fmt(row.avg_rating), net(row.realized_pnl)],
      }))} />
    {rows.length > 6 && !more && <button className="text-action" onClick={() => setMore(true)}>{w("more")}</button>}
    <p>{w("explain")}</p>
  </section>;
}

function EntryCard({ item, edit }: { item: JournalItem; edit: () => void }) {
  const t = useT(), w = journalText(t);
  const long = item.notes.length > 240 || item.notes.split("\n").length > 5;
  return <article className="journal-card">
    <header>
      <Pair symbol={item.symbol} product={item.product} />
      <span>{t(...productLabel[item.product])} · {t(...sideLabel[item.side])} · {t(...statusLabel[item.status])}</span>
      <button className="text-action" onClick={edit}><IconEdit size={16} />{w("edit")}</button>
    </header>
    <p>{utc(item.created_at, true)} UTC · {item.order_id}</p>
    <div className="journal-meta">
      <b>{item.emotion && w(item.emotion)}</b>
      <span>{w("rating")} {item.rating} / 5</span>
      <span>{t("已实现净损益", "Net realized P&L")} {net(item.realized_pnl)} USDT</span>
    </div>
    {long ? <details><summary>{w("moreText")}</summary><div className="journal-notes">{item.notes}</div></details>
      : <div className="journal-notes">{item.notes}</div>}
    <footer>
      {item.tags.map(tag => <span key={tag}>{tag}</span>)}
      {item.updated_at != null && <small>{w("updated")} · {utc(item.updated_at, true)} UTC</small>}
    </footer>
  </article>;
}

function Workspace({ wallet }: { wallet: Portfolio }) {
  const t = useT(), w = journalText(t);
  const [search] = useSearchParams();
  const [filters, setFilters] = useState(() => {
    const symbol = search.get("symbol") ?? "", product = search.get("product") ?? "";
    return { ...blank, symbol: /^[A-Z]{5,12}$/.test(symbol) ? symbol : "",
      product: Object.hasOwn(productLabel, product) ? product : "" };
  });
  const [pages, setPages] = useState<number[]>([]);
  const [orderId, setOrderId] = useState<string>();
  const [result, setResult] = useState<Change>();
  const before = pages[pages.length - 1];
  const owner = wallet.user.id;
  const { data, isError, refetch } = useQuery({
    queryKey: ["exchange", "portfolio", "journal", owner, wallet.sequence, filters, before],
    queryFn: async ({ signal }) => (await api.post<Page>("/exchange/journal/search",
      { ...params(filters), before }, { signal, timeout: 15000 })).data,
    retry: false, gcTime: 0,
  });
  const summary = data?.summary;
  const common = new URLSearchParams(params({ ...blank, symbol: filters.symbol, product: filters.product })).toString();
  return <section className="wallet journal-page">
    <header className="page-top"><h1>{w("title")}</h1>
      <div className="wallet-links">
        <Link className="outline" to={{ pathname: "/review", search: common }}>{t("交易复盘", "Trade review")}</Link>
        <Link className="primary" to={{ pathname: "/orders", search: common }}>{t("订单中心", "Order center")}</Link>
      </div>
    </header>
    <FiltersPanel initial={filters} canExport={!!summary?.count && !isError}
      apply={next => { setPages([]); setFilters(next); setResult(undefined); }} />
    {result && <p className="wallet-note up" role="status">{w(result)}</p>}
    {(!data || isError) && <Loading retry={isError ? () => void refetch() : undefined} />}
    {data && summary && !isError && (summary.count ? <>
      <dl className="panel journal-totals">
        <div><dt>{w("count")}</dt><dd>{summary.count}</dd></div>
        <div><dt>{w("settled")}</dt><dd>{summary.settled}</dd></div>
        <div><dt>{w("avg")}</dt><dd>{fmt(summary.avg_rating)} / 5</dd></div>
        <div><dt>{t("已实现净损益", "Net realized P&L")} · USDT</dt><dd>{net(summary.realized_pnl)}</dd></div>
      </dl>
      <div className="journal-grid">
        <Breakdown data={data} />
        <section className="panel journal-list">
          {data.items.map(item => <EntryCard item={item} key={item.order_id} edit={() => {
            setOrderId(item.order_id);
            setResult(undefined);
          }} />)}
          <div className="ledger-nav">
            <small>{w("ordered")}</small>
            {pages.length > 0 && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
              <IconChevronLeft size={15} />{t("上一页", "Newer")}</button>}
            {data.before != null && <button className="outline" onClick={() => setPages([...pages, data.before!])}>
              {t("下一页", "Older")}<IconChevronRight size={15} /></button>}
          </div>
        </section>
      </div>
    </> : <div className="panel journal-empty">
      <p>{Object.keys(params(filters)).length ? w("noMatch") : w("empty")}</p>
      <Link className="text-action" to={{ pathname: "/orders", search: common }}>{w("write")}</Link>
    </div>)}
    {orderId && <JournalDialog owner={owner} orderId={orderId} close={change => {
      setOrderId(undefined);
      setResult(change);
      if (change) setPages([]);
    }} />}
  </section>;
}

export default function Journal() {
  return <Protected>{wallet => <Workspace key={wallet.user.id} wallet={wallet} />}</Protected>;
}
