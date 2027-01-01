import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { IconChevronLeft, IconChevronRight } from "@tabler/icons-react";
import { useExchange } from "./data";
import { useMedia } from "./useMedia";
import { Dialog } from "./Dialog";
import { EntryDetail } from "./EntryDetail";
import { JournalDialog, type Change } from "./JournalEntry";
import { journalText } from "./locales/journal";
import { optionText } from "./locales/timedOptions";
import { useLocalOrderActions } from "./LocalOrderActions";
import { SpotProgress, SpotTerms } from "./SpotProgress";
import { amount, utc } from "./format";
import { productLabel, sideLabel, useT } from "./language";
import { automationEvent, templateName } from "./strategyLabels";
import { dateLabel, net, statusLabel, TradeReport, useReport, type ReportParams } from "./TradeReport";
import type { Entry, Origin, Portfolio, Product, Side, Template, TradePlan } from "./types";
import { Loading } from "./ui";
import { Pair, Protected, Table } from "./Wallet";

interface Order {
  id: string; sequence: number; created_at: number; updated_at: number;
  symbol: string; product: Product; side: Side; status: keyof typeof statusLabel;
  source: "manual" | Origin; leader: string | null; template?: Template; alias?: string;
  quantity: string; filled: string; remaining: string;
  price: string | null; limit_price: string | null; fee: string; realized_pnl: string | null;
  entries: Entry[];
  plan?: TradePlan;
}
interface Page { items: Order[]; before: number | null }

const resting = (order: Order) => order.status === "PENDING" ||
  (order.status === "PARTIAL" && order.plan?.time_in_force !== "IOC");
const timedEntry = (order: Order) => order.entries[0]?.plan?.timed_return_bps != null ? order.entries[0] : undefined;

type OrderControls = ReturnType<typeof useLocalOrderActions>["buttons"];

function OrderDetail({ order, close, controls }: { order: Order; close: () => void; controls: OrderControls }) {
  const { portfolio } = useExchange();
  const original = order.entries.find(e => e.replaces_order_id)?.replaces_order_id;
  const replacement = order.entries.find(e => e.replaced_by_order_id)?.replaced_by_order_id;
  const day = order.entries.filter(e => Number(e.quantity) > 0 && e.fills?.length).sort((a, b) => b.time - a.time)[0]?.time;
  const review = new URLSearchParams({ symbol: order.symbol, product: order.product, source: order.source });
  if (day != null) {
    review.set("start", dateLabel(day));
    review.set("end", dateLabel(day));
  }
  const t = useT();
  const option = optionText(t), timed = timedEntry(order);
  const [entry, setEntry] = useState<Entry>();
  return <>
    <Dialog title={t("订单详情", "Order details")} close={close}>
      <div className="order-detail">
        <div>
          <Pair symbol={order.symbol} product={order.product} />
          <span>{t(...productLabel[order.product])} · {t(...sideLabel[order.side])}</span>
          <b>{t(...statusLabel[order.status])}</b>
        </div>
        <dl>
          <dt>{t("订单编号", "Order ID")}</dt><dd>{order.id}</dd>
          {order.template && <><dt>{t("策略模板", "Template")}</dt><dd>{templateName(order.template, t)}</dd></>}
          {order.source === "bot" && <><dt>{t("订单来源", "Order source")}</dt><dd>{t("交易机器人", "Trading bots")}</dd></>}
          {order.leader && order.source !== "strategy" && order.source !== "bot" && <><dt>{t("跟单交易员", "Lead trader")}</dt><dd>{order.alias || order.leader}</dd></>}
          <dt>{t("委托时间 (UTC)", "Placed (UTC)")}</dt><dd>{utc(order.created_at, true)}</dd>
          {timed ? <>
            <dt>{option("reference")}</dt><dd>{amount(timed.entry_price)}</dd>
            <dt>{option("stake")}</dt><dd>{amount(timed.collateral)} USDT</dd>
            <dt>{option("profit")}</dt><dd>{timed.plan!.timed_return_bps! / 100}%</dd>
            <dt>{t("到期 (UTC)", "Expiry (UTC)")}</dt><dd>{timed.expires_at && utc(timed.expires_at, true)}</dd>
          </> : <>
          <dt>{t("委托价格", "Limit price")}</dt><dd>{amount(order.limit_price)}</dd>
          <SpotTerms plan={order.plan} active={resting(order)} />
          <dt>{t("成交均价", "Avg. fill")}</dt><dd>{amount(order.price)}</dd>
          <dt>{t("成交 / 委托量", "Filled / Ordered")}</dt><dd>{amount(order.filled)} / {amount(order.quantity)}</dd>
          <dt>{resting(order) ? t("剩余挂单量", "Resting size") : t("未成交量", "Unfilled size")}</dt>
          <dd>{amount(order.remaining)}</dd>
          </>}
          <dt>{t("手续费", "Fee")}</dt><dd>{amount(order.fee)} USDT</dd>
          <dt>{t("已实现净损益", "Net realized P&L")}</dt><dd>{net(order.realized_pnl)}{order.realized_pnl != null && " USDT"}</dd>
        </dl>
        <div className="workflow-actions">
          {resting(order) && portfolio?.active.some(o => o.id === order.id && o.status === "PENDING")
            && controls(order.id, close)}
          {original && <Link className="outline" to={"/orders?order_id=" + encodeURIComponent(original)}>
            {t("查看原单", "View original")}</Link>}
          {replacement && <Link className="outline" to={"/orders?order_id=" + encodeURIComponent(replacement)}>
            {t("查看新单", "View new order")}</Link>}
          {day != null && <Link className="outline" to={"/review?" + review}>
            {t("复盘最近成交日", "Review last fill day")}</Link>}
        </div>
        <h3>{t("订单流水", "Order events")} · {order.entries.length}</h3>
        {order.entries.map(e => <button key={e.sequence} className="ledger-event" onClick={() => setEntry(e)}>
          <span>{automationEvent(e.kind, e.origin, t)} <small>#{e.sequence}</small>
            <time>{utc(e.time, true)} UTC</time></span>
          <span>{e.fills?.length && e.price && e.quantity
            ? amount(e.quantity) + " × " + amount(e.price)
            : <>{net(e.realized_pnl ?? e.amount)} USDT</>}</span>
          <IconChevronRight size={16} />
        </button>)}
      </div>
    </Dialog>
    {entry && <EntryDetail entry={entry} onClose={() => setEntry(undefined)} />}
  </>;
}

function LinkedOrder({ wallet, id, close, controls }: {
  wallet: Portfolio; id: string; close: () => void; controls: OrderControls;
}) {
  const t = useT();
  const exact = useReport<Page>("orders", wallet, { order_id: id });
  // The scoped lookup resolves child fills and UUID aliases to their
  // canonical parent. Never pick an arbitrary row from an ambiguous page.
  const row = !exact.isError && exact.data?.items.length === 1 ? exact.data.items[0] : undefined;
  if (row) {
    const plan = wallet.active.find(x => x.id === row.id)?.plan ?? row.plan;
    return <OrderDetail order={{ ...row, plan }} close={close} controls={controls} />;
  }
  return <Dialog title={t("订单详情", "Order details")} close={close}>
    {exact.isPending && !exact.isPaused ? <Loading /> : <p role="alert">
      {t("无法打开这笔订单，请检查单号和当前账户。", "Could not open this order. Check the ID and your account.")}
    </p>}
  </Dialog>;
}

function OrderList({ wallet, params, write, controls }: {
  wallet: Portfolio; params: ReportParams; write: (id: string) => void; controls: OrderControls;
}) {
  const t = useT(), w = journalText(t);
  const compact = useMedia("(max-width: 700px)");
  const [pages, setPages] = useState<number[]>([]);
  const [search, setSearch] = useSearchParams();
  const selected = search.get("order_id");
  const setSelected = (id?: string) => {
    const next = new URLSearchParams(search);
    if (id) next.set("order_id", id);
    else next.delete("order_id");
    setSearch(next, { replace: true });
  };
  const page = useReport<Page>("orders", wallet, { ...params, before: pages[pages.length - 1] });
  const { data } = page;
  if (!data) return <Loading retry={page.isError ? () => void page.refetch() : undefined} />;
  // Queue position and slice releases can change without a new ledger event.
  // Use the live wallet for those orders, keeping archived event terms intact.
  const active = new Map(wallet.active.map(row => [row.id, row.plan]));
  const items = data.items.map(row => ({ ...row, plan: active.get(row.id) ?? row.plan }));
  const current = items.find(row => row.id === selected);
  const { before } = data;
  const state = (row: Order) => <div>
    <span className={"order-state " + row.status}>{t(...statusLabel[row.status])}</span>
    <SpotProgress plan={row.plan} active={resting(row)} />
  </div>;
  const details = (row: Order) =>
    <button className="text-action" onClick={() => setSelected(row.id)}>{t("详情", "Details")}</button>;
  return <section className="panel activity order-list">
    <Table columns={[
      t("交易对", "Pair"), t("委托时间 (UTC)", "Placed (UTC)"), t("订单来源", "Order source"), t("方向", "Side"),
      ...(compact ? [] : [t("订单状态", "Status")]), t("成交 / 委托量", "Filled / Ordered"), t("成交均价", "Avg. fill"),
      t("手续费", "Fee"), t("已实现损益", "Realized P&L"), t("操作", "Action"),
    ]} rows={items.map(row => ({
      key: row.sequence,
      cells: [
        <div><Pair symbol={row.symbol} product={row.product} /><small>{t(...productLabel[row.product])}</small>
          {compact && <>{state(row)}{details(row)}</>}</div>,
        <time>{dateLabel(row.created_at)}<small>{utc(row.created_at)}</small></time>,
        row.source === "bot" ? t("交易机器人", "Trading bots")
          : row.source === "strategy" ? t("个人策略", "Personal strategy") : row.source === "trader" ? t("社区跟单", "Community copy")
          : row.source === "copy" ? t("自动跟单", "Auto copy") : t("自主交易", "Manual trades"),
        <span className={["LONG", "BUY", "CALL"].includes(row.side) ? "up" : "down"}>{t(...sideLabel[row.side])}</span>,
        ...(compact ? [] : [state(row)]),
        <span>{timedEntry(row) ? `${amount(timedEntry(row)?.collateral)} USDT` : `${amount(row.filled)} / ${amount(row.quantity)}`}</span>,
        <div>{amount(row.price)}
          {row.limit_price && <small>{t("委托价格", "Limit price")} {amount(row.limit_price)}</small>}</div>,
        amount(row.fee), net(row.realized_pnl),
        <div className="order-buttons">
          {resting(row) && controls(row.id)}
          {!compact && details(row)}
          <button className="text-action" onClick={() => write(row.id)}>{w("title")}</button>
        </div>,
      ],
    }))} />
    <div className="ledger-nav">
      <small>{t("手续费与损益以USDT 计。点击详情查看逐笔流水。", "Fees and P&L in USDT. Open details for individual events.")}</small>
      {pages.length > 0 && <button className="outline" onClick={() => setPages(pages.slice(0, -1))}>
        <IconChevronLeft size={15} />{t("上一页", "Newer")}</button>}
      {before != null && <button className="outline" onClick={() => setPages([...pages, before])}>
        {t("下一页", "Older")}<IconChevronRight size={15} /></button>}
    </div>
    {current ? <OrderDetail key={current.id} controls={controls} order={current} close={() => setSelected()} />
      : selected && <LinkedOrder key={selected} controls={controls} wallet={wallet} id={selected} close={() => setSelected()} />}
  </section>;
}

function OrderReport({ wallet }: { wallet: Portfolio }) {
  const w = journalText(useT());
  const [orderId, setOrderId] = useState<string>();
  const [result, setResult] = useState<Change>();
  const orders = useLocalOrderActions();
  return <>
    <TradeReport report="orders" wallet={wallet}>
      {params => <>
        {result && <p className="wallet-note up" role="status">{w(result)}</p>}
        <OrderList controls={orders.buttons} wallet={wallet} params={params} write={id => { setResult(undefined); setOrderId(id); }} />
      </>}
    </TradeReport>
    {orders.editor}
    {orderId && <JournalDialog owner={wallet.user.id} orderId={orderId} close={change => {
      setOrderId(undefined);
      setResult(change);
    }} />}
  </>;
}

export default function Orders() {
  return <Protected>{wallet => <OrderReport key={wallet.user.id} wallet={wallet} />}</Protected>;
}
