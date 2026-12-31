import { useSiteText } from "./TrialProvider";
import { useLayoutEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { IconActivity, IconArrowUpRight, IconDatabase, IconDownload, IconSearch } from "@tabler/icons-react";
import { ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { api } from "../api/client";
import { downloadBlob } from "./CsvButton";
import { GapDetails, RecordingQuality } from "./DataQuality";
import { useExchange } from "./data";
import { findMarkets, fmt, pairName, signed, utc } from "./format";
import { coverage, csv, health, provider, qualityClass, revisionLabel, type History } from "./historyData";
import { localError, useT } from "./language";
import { trialHomeText } from "./locales/trialHome";
import { dateRange } from "./researchModel";
import { intervals, type Interval, type Market, type Snapshot } from "./types";
import { AssetIcon, Loading } from "./ui";
import { Protected } from "./Wallet";
import "./data-center.css";

function Series({ data, digits }: { data: History; digits: number }) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  const [cursor, setCursor] = useState<number>();
  const rows = useMemo(() => new Map(data.rows.map(b => [b.time, b])), [data.rows]);
  const time = cursor ?? data.rows.at(-1)!.time;
  const row = rows.get(time);
  useLayoutEffect(() => {
    const node = ref.current!;
    const chart = createChart(node, {
      width: node.clientWidth, height: node.clientHeight, autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#929dab", attributionLogo: false },
      grid: { horzLines: { color: "#2a3037" }, vertLines: { visible: false } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: data.timeframe !== "1d", secondsVisible: false, minBarSpacing: 0.01 },
      handleScroll: false, handleScale: false,
    });
    const series = chart.addCandlestickSeries({
      upColor: "#0ecb81", downColor: "#ff6073", wickUpColor: "#0ecb81", wickDownColor: "#ff6073",
      borderVisible: false, priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "price", precision: digits, minMove: 10 ** -digits },
    });
    // Explicit whitespace for gaps. Historical sessions never borrow a previous close.
    series.setData([...data.rows.map(b => ({ time: b.time as UTCTimestamp, open: +b.open, high: +b.high,
      low: +b.low, close: +b.close })), ...data.missing.map(ts => ({ time: ts as UTCTimestamp }))]
      .sort((a, b) => a.time - b.time));
    chart.subscribeCrosshairMove(e => setCursor(e.time == null ? undefined : Number(e.time)));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [data, digits]);
  return <>
    <div className="archive-cursor">
      <strong>{utc(time, true).slice(0, data.timeframe === "1d" ? 10 : 16)}</strong>
      {row ? <>
        <span>O {fmt(row.open, digits)}</span><span>H {fmt(row.high, digits)}</span>
        <span>L {fmt(row.low, digits)}</span><span>C {fmt(row.close, digits)}</span>
        <span>{t("成交量", "Volume")} {fmt(row.volume, 6, true)}</span>
        <span>{revisionLabel(row.revision, t)}</span>
      </> : <span className="down">{t("缺失", "Missing")}</span>}
    </div>
    <div className="archive-chart" ref={ref} />
  </>;
}

function ArchiveResult({ data, market, cachedOnly }: { data: History; market: Market; cachedOnly: boolean }) {
  const site = useSiteText();
  const t = useT();
  const label = (ts: number) => utc(ts, true).slice(0, data.timeframe === "1d" ? 10 : 16);
  return <div className="archive-results">
    <div className="archive-stats">
      <span>{t("覆盖率", "Coverage")} <b className={!data.expected ? "" : data.missing.length ? "down" : "up"}>
        {coverage(data.rows.length, data.expected)}</b></span>
      <span>{t("已归档", "Archived")} <b>{data.rows.length} / {data.expected}</b></span>
      <span>{t("复用缓存", "From cache")} <b>{data.cached}</b></span>
      <span>{t("本次新增", "Added now")} <b>{data.added}</b></span>
      <span>{t("缺失", "Missing")} <b>{data.missing.length}</b></span>
      <span>{t("休市", "Closed")} <b>{data.closed}</b></span>
      <button className="outline" disabled={!data.rows.length} onClick={() =>
        downloadBlob(new Blob([csv(data)], { type: "text/csv;charset=utf-8" }),
          [data.source, data.symbol, data.timeframe, label(data.rows[0].time).slice(0, 10),
            label(data.rows.at(-1)!.time).slice(0, 10)].join("-") + ".csv")}>
        <IconDownload size={16} />{t("导出 CSV", "Export CSV")}
      </button>
    </div>
    {cachedOnly && <p role="status">{site?.("cached") ?? t("仅显示本机缓存，未请求补录。", "Showing the local cache. No backfill requested.")}</p>}
    {!data.expected && <p>{t("区间内没有交易日。", "No trading sessions in this range.")}</p>}
    <GapDetails gaps={data.gaps} archive daily={data.timeframe === "1d"} />
    {!!data.rows.length && <Series data={data} digits={market.precision} />}
    <details className="archive-hash">
      <summary>{provider(data.source, t)} {data.reference} · {pairName(market)} · {data.timeframe}
        {!!data.rows.length && <> · {data.revision ? t("区间最新版本", "Latest revision in range") + " #" + data.revision
          : revisionLabel(0, t)} · {t("归档批次", "Archive batches")} ({data.batches.length})</>} · SHA-256</summary>
      {!!data.batches.length && <div className="archive-batches">
        {data.batches.map(batch => <div key={batch.revision}>
          <strong>{revisionLabel(batch.revision, t)}</strong>
          <span>{batch.recorded_at == null ? "—" : utc(batch.recorded_at, true) + " UTC"}</span>
          <span>{t("K 线数", "Bars")} {batch.count}</span>
        </div>)}
      </div>}
      <code>{data.fingerprint}</code></details>
  </div>;
}

function ArchiveForm({ market, snapshot }: { market: Market; snapshot: Snapshot }) {
  const t = useT();
  const daily = snapshot.source === "public" && market.category !== "crypto";
  const [frame, setFrame] = useState<Interval>(daily ? "1d" : "4h");
  const [dates, setDates] = useState(() => dateRange(snapshot.time, 90));
  const yesterday = dateRange(snapshot.time, 1).end;
  const query = useMutation({
    mutationFn: async (cachedOnly: boolean) => (await api.get<History>("/exchange/archive", {
      params: { symbol: market.symbol, timeframe: frame, ...dates, cached_only: cachedOnly }, timeout: 150000,
    })).data,
  });
  const days = (Date.parse(dates.end) - Date.parse(dates.start)) / 86400000 + 1;
  const bad = days > 1096 || days < 1 || !Number.isFinite(days) || dates.end > yesterday ||
    (market.category === "crypto" && days * ({ "1m": 1440, "5m": 288, "15m": 96, "1h": 24, "4h": 6, "1d": 1 }[frame]) > 10000);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    // Only the explicit archive action may fetch missing bars from a provider.
    const button = (e.nativeEvent as SubmitEvent).submitter;
    if (!query.isPending && !bad) query.mutate(button?.getAttribute("value") !== "archive");
  };
  return <section className="panel archive-form">
    <div className="data-heading"><h2><IconDatabase size={20} />{t("历史数据", "Historical data")}</h2>
      <b>{pairName(market)}</b></div>
    {daily && !market.reference ? <p>{t("此品种暂无公开日线。", "No public daily series for this market.")}</p> : <>
      <p>{daily ? t("参考日线按交易日标注，日期不代表实际开盘时间。", "Daily reference bars use session dates, not opening timestamps.")
        : t("只收录截至昨天的完整 UTC 日期。", "Includes completed UTC dates through yesterday.")}</p>
      <form onSubmit={submit}><fieldset disabled={query.isPending}>
        <label>{t("周期", "Interval")}<select value={frame} onChange={e => {
          setFrame(e.target.value as Interval);
          query.reset();
        }}>{(daily ? ["1d"] : intervals).map(i => <option key={i}>{i}</option>)}</select></label>
        {(["start", "end"] as const).map(k => <label key={k}>
          {k === "start" ? t("开始日期", "Start date") : t("结束日期", "End date")}
          <input type="date" required min="2000-01-01" max={yesterday} value={dates[k]}
            onChange={e => { setDates({ ...dates, [k]: e.target.value }); query.reset(); }} />
        </label>)}
        <div className="archive-actions">
          <button type="submit" className="outline" disabled={bad || query.isPending}>
            {query.isPending && query.variables ? t("读取中…", "Loading…") : t("只查缓存", "Cache only")}</button>
          <button type="submit" value="archive" className="primary" disabled={bad || query.isPending}>
            {query.isPending && !query.variables ? t("正在归档…", "Archiving…") : t("查询并归档", "Load and archive")}</button>
        </div>
      </fieldset></form>
      <div className="archive-presets">
        {[5, 30, 90, 365, 1095].map(n => <button key={n} disabled={query.isPending} onClick={() => {
          setDates(dateRange(snapshot.time, n)); query.reset();
        }}>{n}{t("天", "d")}</button>)}
      </div>
      <p className={bad ? "down" : ""}>{t("最多 1,096 天、10,000 根 K 线。再次查询只补齐缺口。", "Up to 1,096 days and 10,000 bars. Repeat to fill gaps.")}</p>
      {query.isError && <p role="alert" className="down">{(query.error as { response?: { status: number } }).response?.status === 400
        ? t("请缩短区间或改用更大周期。", "Choose fewer days or a longer interval.") : localError(query.error, t)}</p>}
      {query.data && <ArchiveResult data={query.data} market={market} cachedOnly={query.variables} />}
    </>}
  </section>;
}

function Metrics({ m, mode, stale }: { m: Market; mode: Snapshot["source"]; stale: boolean }) {
  const site = useSiteText();
  const t = useT();
  const live = mode === "public";
  const session = m.session;
  const source = provider(mode === "local_synthetic" ? "local_synthetic" : m.source, t);
  const price = (v?: string | null) => fmt(v, m.precision);
  return <section className="panel data-metrics">
    <div className="data-heading"><h2><AssetIcon market={m} size={26} />{pairName(m)}</h2>
      <Link to={"/futures/" + m.symbol}>{t("交易", "Trade")} <IconArrowUpRight size={15} /></Link></div>
    <p>{source} {m.reference} {m.transport && "· " + (m.transport === "primary" ? t("主站", "Primary") : t("备用站", "Backup"))}</p>
    <dl>
      <div><dt>{t("最新价", "Last")}</dt><dd>{price(m.last_price)}</dd></div>
      <div><dt>{t("标记价", "Mark")}</dt><dd>{price(m.mark_price)}</dd></div>
      <div><dt>{t("指数价", "Index")}</dt><dd>{price(m.index_price)}</dd></div>
      {live && m.category === "crypto" && <>
        <div><dt>OKX · {m.comparison_at && utc(m.comparison_at)}</dt><dd>{price(m.comparison_price)}</dd></div>
        <div><dt>{t("跨市场偏差", "Venue spread")}</dt><dd>{m.deviation_pct == null ? "—" : signed(m.deviation_pct, 4) + "%"}</dd></div>
      </>}
      <div><dt>{t("报价状态", "Feed status")}</dt><dd className={qualityClass(m, stale)}>{health(m, stale, t)}</dd></div>
      <div><dt>{t("交易日历", "Calendar")}</dt><dd>{session?.calendar === "teaching_utc" ? t("教学时段", "Practice hours") : session?.calendar}</dd></div>
      {session?.close && session.open && <div><dt>{t("收市", "Closes")}</dt><dd>{utc(session.close, true)}</dd></div>}
      {session?.next_open && <div><dt>{t("下次开市", "Next open")}</dt><dd>{utc(session.next_open, true)}</dd></div>}
      <div><dt>{t("报价时间", "Observed")} · UTC</dt><dd>{m.observed_at ? utc(m.observed_at, true) : "—"}</dd></div>
      {m.source === "binance_spot" && <>
        <div><dt>{t("盘口事件", "Depth event")} · UTC</dt><dd>{m.depth_event_at
          ? utc(m.depth_event_at, true) : t("未核实", "Unverified")}</dd></div>
        <div><dt>{t("接收盘口", "Depth received")} · UTC</dt><dd>{m.depth_received_at ? utc(m.depth_received_at, true) : "—"}</dd></div>
        <div><dt>{site?.("published") ?? t("本机发布", "Published")} · UTC</dt><dd>{m.sample ? utc(m.sample, true) : "—"}</dd></div>
      </>}
    </dl>
    <p>{mode === "trial_quotes" ? trialHomeText(t)(m.source === "hyperliquid_xyz" ? "contract" : m.source === "gtrade_fx" ? "reference" : "feedData") : live && m.category === "crypto"
      ? t("指数取 Binance 标记价与 OKX 参考价的均值，仅供比较。偏差超过 3% 时暂停成交。", "The index averages the Binance mark and OKX reference for comparison. Spreads above 3% pause fills.")
      : live ? t("参考行情仅用于本机练习，可能存在延迟。", "Reference quotes are for simulation and may be delayed.")
        : t("按本机逐笔行情生成，未接入外部指数。", "Generated from simulated trades. No external index.")}</p>
  </section>;
}

function Dashboard({ snapshot, stale, owner }: { snapshot: Snapshot; stale: boolean; owner: string }) {
  const t = useT();
  const [symbol, select] = useState("BTCUSDT");
  const [term, search] = useState("");
  const { markets, source, time } = snapshot;
  const current = markets.find(m => m.symbol === symbol) ?? markets[0];
  const matching = findMarkets(markets, term);
  return <div className="data-center">
    <header className="data-heading">
      <h1>{t("数据中心", "Data center")}</h1>
      <Link className="outline" to="/research">{t("量化回测", "Research")} <IconArrowUpRight size={16} /></Link>
    </header>
    <section className="panel data-monitor">
      <div className="data-heading">
        <h2><IconActivity size={20} />{t("行情质量", "Feed quality")}</h2>
        <span>{t("正常", "Healthy")} <b className="up">{stale ? 0 : markets.filter(m => m.quality === "ok").length} / {markets.length}</b> · {utc(time)} UTC</span>
        <label><IconSearch size={16} /><input type="search" aria-label={t("筛选品种", "Filter markets")}
          placeholder={t("筛选品种", "Filter markets")} value={term} onChange={e => search(e.target.value)} /></label>
      </div>
      <div className="monitor-rows">
        {matching.map(m => <button type="button" aria-pressed={symbol === m.symbol} key={m.symbol}
          onClick={() => select(m.symbol)}>
          <strong><AssetIcon market={m} size={21} />{pairName(m)}</strong>
          <span>{provider(source === "local_synthetic" ? "local_synthetic" : m.source, t)} {m.reference}</span>
          <span>{m.age_seconds == null ? "—" : fmt(m.age_seconds, 0) + " s"}</span>
          <b className={qualityClass(m, stale)}>{health(m, stale, t)}</b>
        </button>)}
        {!matching.length && <p className="empty">{t("没有匹配的交易对", "No matches")}</p>}
      </div>
    </section>
    <RecordingQuality market={current} source={source} owner={owner} />
    <Metrics m={current} mode={source} stale={stale} />
    {source !== "trial_quotes" &&
      <ArchiveForm key={source + ":" + current.symbol} market={current} snapshot={snapshot} />}
  </div>;
}

export default function DataCenter() {
  const { snapshot, stale, marketFailed, refresh } = useExchange();
  return <Protected>{wallet => snapshot?.markets.length
    ? <Dashboard key={wallet.user.id} owner={wallet.user.id} snapshot={snapshot} stale={stale} />
    : <Loading retry={marketFailed ? refresh : undefined} />}</Protected>;
}
