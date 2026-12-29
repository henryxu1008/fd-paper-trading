import { Fragment, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigationType, useSearchParams } from "react-router-dom";
import { IconAdjustmentsHorizontal, IconArrowRight, IconChevronDown, IconRestore } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { CsvButton } from "./CsvButton";
import { CommandLookup } from "./CommandLookup";
import { useExchange } from "./data";
import { OrderViews } from "./OrderViews";
import { orderText } from "./locales/orderCenter";
import { useMedia } from "./useMedia";
import { amount, pairName, tone, utc } from "./format";
import { productLabel, useT } from "./language";
import type { Portfolio } from "./types";
import "./trade-report.css";

export const statusLabel = {
  PENDING: ["待成交", "Pending"], PARTIAL: ["部分成交", "Partially filled"],
  FILLED: ["已成交", "Filled"], CANCELLED: ["已撤单", "Cancelled"],
  ACTIVE: ["持仓中", "Open position"], CLOSED: ["已平仓", "Closed"],
  LIQUIDATED: ["已强平", "Liquidated"], EXPIRED: ["已到期", "Expired"],
} satisfies Record<string, [string, string]>;

export function net(value: string | null) {
  return value == null ? "—" : <span className={tone(value)}>{Number(value) > 0 && "+"}{amount(value)}</span>;
}

type Report = "orders" | "review";
export type ReportParams = Record<string, string | number | undefined>;
const day = 86400;
export const dateLabel = (seconds: number) => utc(seconds, true).slice(0, 10);

export function useReport<T>(report: Report, wallet: Portfolio, params: ReportParams) {
  return useQuery({
    queryKey: ["exchange", "portfolio", report, wallet.user.id, wallet.sequence, params],
    queryFn: async ({ signal }) => (await api.get<T>("/exchange/" + report, {
      params, signal, timeout: 15000,
    })).data,
  });
}

export function TradeReport({ report, wallet, children }: {
  report: Report; wallet: Portfolio; children: (params: ReportParams) => ReactNode;
}) {
  const t = useT();
  const { snapshot } = useExchange();
  const [search, setSearch] = useSearchParams();
  // With deferred routing, an earlier replace can commit between two edits.
  // Only retire the draft when its own URL lands, or on back/forward or push.
  const navigation = useNavigationType();
  const pending = useRef<URLSearchParams>();
  useLayoutEffect(() => {
    if (navigation !== "REPLACE" || pending.current?.toString() === search.toString()) pending.current = undefined;
  }, [navigation, search]);
  function apply(next: URLSearchParams) {
    pending.current = next;
    setSearch(next, { replace: true });
  }
  const orders = report === "orders";
  const narrow = useMedia("(max-width: 700px)");
  const [expanded, setExpanded] = useState(false);
  const compact = orders && narrow;
  const titles = { orders: t("订单中心", "Order center"), review: t("交易复盘", "Trade review") };
  const other = orders ? "review" : "orders";
  const today = dateLabel(wallet.time);
  const start = search.get("start") ?? (orders ? "" : dateLabel(wallet.time - 29 * day));
  const end = search.get("end") ?? (orders ? "" : today);
  const source = search.get("source") ?? "";
  const symbol = search.get("symbol") ?? "";
  const product = search.get("product") ?? "";
  const status = search.get("status") ?? "";
  const sources = new Map([
    ["manual", t("自主交易", "Manual trades")], ["copy", t("自动跟单", "Auto copy")],
    ["strategy", t("个人策略", "Personal strategy")], ["bot", t("交易机器人", "Trading bots")],
    ["trader", t("社区跟单", "Community copy")],
  ]);
  const common = new URLSearchParams();
  if (/^[A-Z]{5,12}$/.test(symbol)) common.set("symbol", symbol);
  if (sources.has(source)) common.set("source", source);
  if (Object.hasOwn(productLabel, product)) common.set("product", product);
  const journal = new URLSearchParams(common);
  journal.delete("source");
  // Dates in the form are inclusive UTC calendar days. The API end is exclusive.
  const from = start ? Date.parse(start + "T00:00:00Z") / 1000 : undefined;
  const until = end ? Date.parse(end + "T00:00:00Z") / 1000 + day : undefined;
  const params = {
    ...Object.fromEntries(common), start: from, end: until,
    status: orders && Object.hasOwn(statusLabel, status) ? status : undefined,
  };
  const invalid = (from != null && (!Number.isFinite(from) || from < 0 || dateLabel(from) !== start))
    || (until != null && (!Number.isFinite(until) || until < day || dateLabel(until - day) !== end))
    || (from != null && until != null && until <= from) || (!orders && (from == null || until == null));
  const error = invalid || (!orders && (start > today || end > today))
    ? t("请选择有效的日期范围。", "Choose a valid date range.")
    : !orders && from != null && until != null && until - from > 366 * day
      ? t("复盘区间最长为 366 天。", "Select up to 366 days for review.") : "";
  const update = (field: string, value: string) => {
    const next = new URLSearchParams(pending.current ?? search);
    if (value || (!orders && (field === "start" || field === "end"))) next.set(field, value);
    else next.delete(field);
    apply(next);
  };
  const key = JSON.stringify(params);
  return <div className="wallet trade-report">
    <header className="page-top"><h1>{titles[report]}</h1>
      <div className="wallet-links">
        <Link className="outline" to={{ pathname: "/journal", search: journal.toString() }}>{t("交易日志", "Trading journal")}</Link>
        <Link className="outline" to={{ pathname: "/" + other, search: common.toString() }}>
          {titles[other]}<IconArrowRight size={15} />
        </Link>
      </div>
    </header>
    {orders && <OrderViews local symbol={common.get("symbol") ?? undefined} />}
    {orders && <CommandLookup key={wallet.user.id} owner={wallet.user.id} />}
    {compact && <button type="button" className="outline report-expand" aria-expanded={expanded} aria-controls="report-controls"
      onClick={() => setExpanded(open => !open)}>
      <IconAdjustmentsHorizontal size={16} />{orderText(t)("filters")}
      <span>{[common.get("symbol"), common.has("product") && t(...productLabel[product as keyof typeof productLabel]),
        sources.get(source), params.status && t(...statusLabel[params.status as keyof typeof statusLabel]),
        start && t("开始日期 (UTC)", "Start date (UTC)") + " " + start,
        end && t("结束日期 (UTC)", "End date (UTC)") + " " + end].filter(Boolean).join(" · ")}</span>
      <IconChevronDown size={16} />
    </button>}
    <div id="report-controls" className="panel report-controls" hidden={compact && !expanded}>
      <div className="report-filters">
        <label>{t("交易对筛选", "Market filter")}
          <select value={common.get("symbol") ?? ""} onChange={e => update("symbol", e.target.value)}>
            <option value="">{t("全部交易对", "All markets")}</option>
            {snapshot?.markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
          </select>
        </label>
        <label>{t("交易产品", "Product")}
          <select value={common.get("product") ?? ""} onChange={e => update("product", e.target.value)}>
            <option value="">{t("全部产品", "All products")}</option>
            {Object.entries(productLabel).map(([value, words]) => <option key={value} value={value}>{t(...words)}</option>)}
          </select>
        </label>
        <label>{t("订单来源", "Order source")}
          <select value={common.get("source") ?? ""} onChange={e => update("source", e.target.value)}>
            <option value="">{t("全部来源", "All sources")}</option>
            {Array.from(sources, ([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {orders && <label>{t("订单状态", "Order status")}
          <select value={params.status ?? ""} onChange={e => update("status", e.target.value)}>
            <option value="">{t("全部状态", "All statuses")}</option>
            {Object.entries(statusLabel).map(([value, words]) => <option key={value} value={value}>{t(...words)}</option>)}
          </select>
        </label>}
        <label>{t("开始日期 (UTC)", "Start date (UTC)")}
          <input type="date" min="1970-01-01" max={orders ? undefined : today} value={start}
            onChange={e => update("start", e.target.value)} />
        </label>
        <label>{t("结束日期 (UTC)", "End date (UTC)")}
          <input type="date" min="1970-01-01" max={orders ? undefined : today} value={end}
            onChange={e => update("end", e.target.value)} />
        </label>
      </div>
      <div className="report-actions">
        <p>{orders ? t("按委托日期筛选，含起止两日。", "Filter by placement date, inclusive.") :
          t("按成交日期筛选，仅统计最近一次重置后的交易。", "By execution date, since the last reset only.")}</p>
        <button onClick={() => apply(new URLSearchParams())}><IconRestore size={16} />
          {t("重置筛选", "Reset filters")}</button>
        {!error && <CsvButton key={key} report={report} params={params} />}
      </div>
    </div>
    {error && <p role="alert" className="down">{error}</p>}
    {!error && <Fragment key={key}>{children(params)}</Fragment>}
  </div>;
}
