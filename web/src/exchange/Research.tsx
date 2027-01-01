import { useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { hashKey, useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { useSessionMutation } from "./sessionMutation";
import { IconArrowUpRight, IconChartAreaLine, IconLock, IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { useExchange } from "./data";
import { fmt } from "./format";
import { errorCode, localError, useT, type Translate } from "./language";
import { ResearchReport } from "./ResearchReport";
import { FrozenStudy, StrategyMonitor } from "./ResearchWorkbench";
import { recover, remember, type FrozenRun, type Study } from "./researchLock";
import { barsPerDay, dateRange, limits, readPlan, reportLabel, suggestedWindows, toDraft, type Cost, type Draft, type Report,
  type Settings, type Summary } from "./researchModel";
import { defaults } from "./strategyInputs";
import { initialMember, ResearchStrategies } from "./ResearchStrategies";
import type { Market, Snapshot } from "./types";
import { Loading } from "./ui";
import { type Catalog, useStrategyCatalog } from "./useStrategyCatalog";
import { Protected } from "./Wallet";
import "./leaders.css";
import "./strategies.css";
import "./workshop.css";
import "./research.css";

const endpoint = "/exchange/research";
const costLabels: Record<Cost, [string, string]> = {
  fee_bps: ["手续费", "Fee"], slippage_bps: ["滑点", "Slippage"],
  delay_bars: ["成交延迟（根）", "Fill delay (bars)"], participation_pct: ["成交量上限", "Volume cap"],
  train_bars: ["训练窗口（根）", "Train bars"], test_bars: ["验证窗口（根）", "Test bars"],
};

function initialPlan(catalog: Catalog, snapshot: Snapshot): Draft {
  const symbol = catalog.symbols.includes("BTCUSDT") ? "BTCUSDT" : catalog.symbols[0];
  const first = catalog.templates[0];
  return {
    ...dateRange(snapshot.time, 90), timeframe: "4h", symbols: [symbol], budget: "1000",
    members: [initialMember(first, snapshot.markets.find(m => m.symbol === symbol))],
    objective: "return_pct", mode: "rolling", train_bars: "180", test_bars: "90",
    fee_bps: String(Number(catalog.fee) * 10000), slippage_bps: "5", delay_bars: "1", participation_pct: "1",
  };
}

function runError(error: unknown, t: Translate, replay = false) {
  const code = errorCode(error);
  if (code === "research_lookahead")
    return t("时序核验发现未来数据影响结果，未保存报告。", "Chronology checks found look-ahead bias. No report was saved.");
  if (code === "research_drift")
    return t("同一实验的结果已变化，复算已停止。", "Results changed for the same experiment. Replay stopped.");
  if (code === "research_changed")
    return t("锁定的行情、参数或引擎版本已变化。请解锁并重新检查。", "Locked data, settings or engine changed. Unlock and review.");
  if (replay && code === "feed_stale")
    return t("缓存数据缺失或版本已变，无法按原报告复算。", "Cached data is missing or changed. The original run cannot be replayed.");
  if (code === "feed_stale")
    return <>{t("历史数据不完整，请到数据中心检查所选区间。", "History is incomplete. Check the period in the data center.")}
      {" "}<Link to="/data-center" className="gold">{t("数据中心", "Data center")} ↗</Link></>;
  if (code === "invalid_strategy" || code === "validation_error")
    return t("请检查首笔金额、分配预算及指标预热所需的 K 线数。", "Check first order size, budget per market and indicator warm-up length.");
  return localError(error, t);
}

function PlanPreview({ plan, count, error }: { plan: ReturnType<typeof readPlan>; count: number; error?: string }) {
  const t = useT();
  const { bars, windows, settings: s } = plan;
  return <section className="panel strategy-result research-preview">
    <div className="strategy-market"><h2>{t("回测计划", "Backtest plan")}</h2>
      <small>{s.timeframe} · UTC</small></div>
    {error ? <p>{error}</p> : <>
      <dl className="strategy-stats">
        <div><dt>{t("每个品种的 K 线数", "Bars per market")}</dt><dd>{fmt(bars, 0)}</dd></div>
        <div><dt>{t("每个品种的预算", "Budget per market")}</dt><dd>{fmt(Number(s.budget) / s.symbols.length)} USDT</dd></div>
        <div><dt>{t("参数组合", "Combinations")}</dt><dd>{count}</dd></div>
      </dl>
      <div className="strategy-equity">
        <div className="form-row"><time>{s.start}</time><time>{s.end}</time></div>
        <div className="research-timeline">
          {Array.from({ length: windows || 1 }, (_, i) => <div key={i}>
            <span style={{ marginLeft: (100 * i * s.test_bars / bars) + "%", width: windows ? (100 * s.train_bars / bars) + "%" : "100%" }} />
            {!!windows && <b style={{ width: (100 * s.test_bars / bars) + "%" }} />}
          </div>)}
        </div>
        <div className="research-key">
          <span>{t("样本内", "In-sample")}</span>
          {!!windows && <span>{t("样本外", "Out-of-sample")} × {windows}</span>}
        </div>
      </div>
      <p>{windows === 1
        ? t("仅在训练期选参，剩余数据全部用于一次样本外验证。", "Tune on training bars, then evaluate once on all remaining bars.")
        : windows ? t("每次只用训练期选择参数，验证期依次向后滚动。报告仅汇总样本外表现。",
          "Each training window selects parameters for the next test window. The report only aggregates out-of-sample results.")
        : t("同一区间用于选择参数和评估收益，结果可能过于乐观。", "Using the same period for tuning and evaluation can overstate returns.")}</p>
    </>}
    <p>{t("运行后自动保存到当前账户，可比较历史报告。回测不会占用账户额度。", "Runs are saved to this account for comparison. Backtests use no account balance.")}</p>
  </section>;
}

function Workspace({ catalog, owner, snapshot }: { catalog: Catalog; owner: string; snapshot: Snapshot }) {
  const t = useT();
  const yesterday = dateRange(snapshot.time, 1).end;
  const [locked, setLocked] = useState(() => recover(owner, catalog, yesterday, t));
  const [draft, setDraft] = useState(() => locked ? toDraft(locked.settings) : initialPlan(catalog, snapshot));
  const [storageFailed, setStorageFailed] = useState(false);
  const customWindows = useRef(!!locked);
  function persist(next: FrozenRun | null) {
    setLocked(next);
    setStorageFailed(!remember(owner, next));
  }
  const prepare = useSessionMutation({
    mutationFn: async (body: Study) =>
      (await api.post<{ experiment_lock: string }>(endpoint + "/lock", body, { timeout: 120000 })).data,
    onSuccess({ experiment_lock }, { request_id, ...settings }) {
      persist({ request_id, settings, experiment_lock, submitted: false });
    },
  });
  const update = (changes: Partial<Draft>) => {
    if ("train_bars" in changes || "test_bars" in changes) customWindows.current = true;
    const range = "timeframe" in changes || "start" in changes || "end" in changes;
    const next = { ...draft, ...changes };
    setDraft(range && !customWindows.current ? { ...next, ...suggestedWindows(next) } : next);
  };
  const { symbols, members, mode } = draft;
  const market = (symbol: string): Market | undefined => snapshot.markets.find(m => m.symbol === symbol);
  const plan = readPlan(draft, catalog.templates, yesterday, t);
  const { count, error } = plan;
  const cache = useQueryClient();
  const key = ["exchange", "portfolio", "research", owner];
  const [selected, setSelected] = useState<string>();
  const history = useInfiniteQuery({
    queryKey: key, initialPageParam: undefined as number | undefined,
    queryFn: async ({ signal, pageParam }) =>
      (await api.get<{ items: Summary[] }>(endpoint, { signal, params: { before: pageParam }, timeout: 15000 })).data.items,
    getNextPageParam: page => page.length >= 50 ? page[page.length - 1].version : undefined,
  });
  const items = history.data?.pages.flat() ?? [];
  const current = selected ?? items[0]?.id;
  const detail = useQuery({
    queryKey: [...key, current], enabled: !!current, staleTime: Infinity, gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<Report>(endpoint + "/" + current, { signal, timeout: 30000 })).data,
  });
  const result = useRef<HTMLDivElement>(null);
  const last = useRef<{ hash: string; id: string }>();
  const run = useSessionMutation({
    mutationFn: async (body: Study) =>
      (await api.post<Report>(endpoint, body, { timeout: 120000 })).data,
    retry: false, gcTime: 0,
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!error && !locked && !prepare.isPending) save(plan.settings);
  }
  function selectReport(id: string) {
    setSelected(id);
    void cache.invalidateQueries({ queryKey: key, exact: true });
    result.current?.scrollIntoView?.({ block: "start" });
  }
  function save(settings: Settings, pinned?: FrozenRun) {
    if (run.isPending || prepare.isPending || (locked && !pinned)) return;
    if (prepare.isError) prepare.reset();
    // A transport failure can happen after the server saved the report.
    const hash = hashKey([settings]);
    if (last.current?.hash !== hash) last.current = { hash, id: crypto.randomUUID() };
    if (pinned) persist({ ...pinned, submitted: true });
    run.mutate({ ...settings, request_id: pinned?.request_id ?? last.current.id }, {
      onError() {
        if (pinned) void cache.invalidateQueries({ queryKey: ["exchange", "research-receipt", owner, pinned.request_id] });
      },
      onSuccess(report) {
        last.current = undefined;
        const { result: data, ...metadata } = report;
        cache.setQueryData([...key, report.id], report);
        cache.setQueryData<InfiniteData<Summary[]>>(key, old => {
          const pages = old?.pages.map(page => page.filter(row => row.id !== report.id)) ?? [[]];
          pages[0].unshift({ ...metadata, stats: data.stats });
          return { pages, pageParams: old?.pageParams ?? [undefined] };
        });
        if (pinned) persist(null);
        selectReport(report.id);
      },
    });
  }

  function toggle(symbol: string) {
    const next = symbols.includes(symbol) ? symbols.filter(s => s !== symbol) : [...symbols, symbol];
    if (!next.length || next.length > 4) return;
    update({ symbols: next, members: next[0] === symbols[0] ? members : members.map(row => {
      const definition = catalog.templates.find(d => d.id === row.template);
      if (!definition) return row;
      return { ...row, values: { ...row.values, quantity: defaults(definition, market(next[0])).quantity } };
    }) });
  }
  function numeric(field: Cost) {
    const [min, max] = limits[field];
    const unit = field.endsWith("_bps") ? " · bp" : field === "participation_pct" ? " · %" : "";
    return <label key={field}><span>{t(...costLabels[field])}{unit}</span>
      <input type="number" min={min} max={max} step={field.endsWith("_bars") ? 1 : "any"}
        placeholder={min + " – " + max} value={draft[field]} onChange={e => update({ [field]: e.target.value })} />
    </label>;
  }
  const form = useRef<HTMLFormElement>(null);
  return <div className="strategy-layout research-workspace">
    <form className="panel" ref={form} onSubmit={submit}>
      {locked && <FrozenStudy owner={owner} run={locked} pending={run.isPending}
        start={() => save({ ...locked.settings, experiment_lock: locked.experiment_lock }, locked)}
        unlock={() => { persist(null); run.reset(); }}
        open={id => { persist(null); run.reset(); selectReport(id); }} />}
      {locked && run.isError && <p role="alert" className="down">{runError(run.error, t)}</p>}
      {storageFailed && <p role="alert" className="gold">{t("此浏览器无法保存恢复信息，刷新前请记录实验指纹。",
        "Recovery storage is unavailable. Record the experiment fingerprint before reloading.")}</p>}
      <fieldset className="strategy-form" disabled={run.isPending || prepare.isPending || !!locked}>
        <div className="strategy-market"><h2>{t("回测设置", "Backtest settings")}</h2>
          <button type="button" className="text-action" onClick={() => {
            customWindows.current = false;
            setDraft(initialPlan(catalog, snapshot));
          }}>
            <IconRefresh size={15} />{t("恢复默认参数", "Restore defaults")}</button></div>
        <div>
          <div className="form-row">{t("交易对", "Pair")}<b>{symbols.length} / 4</b></div>
          <div className="research-pairs">
            {catalog.symbols.map(s => <button type="button" key={s} aria-label={s} aria-pressed={symbols.includes(s)}
              disabled={symbols.includes(s) ? symbols.length === 1 : symbols.length === 4}
              onClick={() => toggle(s)}>{market(s)?.base ?? s}</button>)}
          </div>
        </div>
        <div className="research-options">
          {Object.keys(barsPerDay).map(tf => <button type="button" key={tf} aria-pressed={draft.timeframe === tf}
            onClick={() => update({ timeframe: tf as Draft["timeframe"] })}>{tf}</button>)}
        </div>
        <div className="strategy-parameters">
          <label>{t("开始日期", "Start date")} · UTC<input type="date" value={draft.start} min="2000-01-01" max={yesterday} onChange={e => update({ start: e.target.value })} /></label>
          <label>{t("结束日期", "End date")} · UTC<input type="date" value={draft.end} min="2000-01-01" max={yesterday} onChange={e => update({ end: e.target.value })} /></label>
        </div>
        <div className="research-options">
          {[30, 90, 365, 730].map(n => {
            const span = dateRange(snapshot.time, n);
            return <button type="button" key={n} onClick={() => update(span)}
              aria-pressed={draft.start === span.start && draft.end === span.end}>{n}D</button>;
          })}
        </div>
        <ResearchStrategies draft={draft} templates={catalog.templates} split={plan.split} market={market(symbols[0])} update={update} />
        <label>{t("优化目标", "Objective")}
          <select value={draft.objective} onChange={e => update({ objective: e.target.value as Draft["objective"] })}>
            <option value="return_pct">{t("最高收益率", "Highest return")}</option>
            <option value="sharpe">{t("最高夏普比率", "Highest Sharpe")}</option>
            <option value="drawdown_pct">{t("最低最大回撤", "Lowest max drawdown")}</option>
          </select>
        </label>
        <div className="research-options">
          <button type="button" aria-pressed={mode === "in_sample"} onClick={() => update({ mode: "in_sample" })}>{t("样本内", "In-sample")}</button>
          <button type="button" aria-pressed={mode === "holdout"} onClick={() => update({ mode: "holdout" })}>{t("单次样本外", "Holdout")}</button>
          <button type="button" aria-pressed={mode === "rolling"} onClick={() => update({ mode: "rolling" })}>{t("滚动样本外", "Walk-forward")}</button>
        </div>
        {mode !== "in_sample" && <div className="strategy-parameters">{numeric("train_bars")}
          {mode === "rolling" ? numeric("test_bars") : <label>{t(...costLabels.test_bars)}
            <input value={plan.settings.test_bars > 0 ? plan.settings.test_bars : "—"} readOnly />
          </label>}
        </div>}
        <h2>{t("成交假设", "Execution model")}</h2>
        <div className="strategy-parameters">
          {numeric("fee_bps")}{numeric("slippage_bps")}{numeric("delay_bars")}{numeric("participation_pct")}
        </div>
        <p>{t("延迟 1 根表示下一根开盘成交。深度按上一根成交量占比估算。1 bp = 0.01%。",
          "A one-bar delay fills at the next open. Depth uses a share of the prior bar’s volume. 1 bp = 0.01%.")}</p>
        <div className="form-row">{t("参数组合", "Combinations")}<b>{count || "—"} / 24</b></div>
        {items.length > 0 && !error && <details className="research-update">
          <summary>{t("回测计划", "Backtest plan")} · {fmt(plan.bars, 0)} × {symbols.length}</summary>
          <PlanPreview plan={plan} count={count} />
        </details>}
        {error && <p role="alert" className="down">{error}</p>}
        {!locked && run.isError && !run.variables?.replay_of && !error && <p role="alert" className="down">{runError(run.error, t)}</p>}
        {!locked && <>
          {prepare.isError && <p role="alert" className="down">{runError(prepare.error, t)}</p>}
          <button className="primary" disabled={!!error || run.isPending}>
            <IconChartAreaLine size={18} />{run.isPending ? t("回测中…", "Testing…") : t("运行并保存", "Run and save")}
          </button>
          <button type="button" className="outline" disabled={!!error}
            onClick={() => {
              run.reset();
              prepare.mutate({ ...plan.settings, request_id: crypto.randomUUID() }, {
                onSuccess: () => form.current?.scrollIntoView?.({ block: "start" }),
              });
            }}>
            <IconLock size={16} aria-hidden />{prepare.isPending ? t("正在锁定…", "Locking…") : t("锁定实验", "Lock experiment")}
          </button>
          <p>{t("先锁定历史行情、参数和费用。当前标签页会保留设置与请求号，服务重启后可继续。",
            "Pin data, parameters and costs first. This tab keeps the settings and request ID for recovery after a restart.")}</p>
        </>}
      </fieldset>
    </form>
    <div className="research-output" ref={result} aria-busy={run.isPending}>
      {history.isError && <Loading retry={() => void history.refetch()} />}
      {items.length > 0 && <label className="research-select">{t("历史报告", "Saved reports")}
        <select value={current} disabled={run.isPending} onChange={e => setSelected(e.target.value)}>
          {items.map(row => <option value={row.id} key={row.id}>
            {reportLabel(row)}
          </option>)}
        </select>
      </label>}
      {history.hasNextPage && <button className="outline" disabled={history.isFetching || run.isPending}
        onClick={() => void history.fetchNextPage()}>{t("更早的报告", "Older reports")}</button>}
      {history.isPending || (current && detail.isPending) ? <Loading /> : detail.isError
        ? <Loading retry={() => void detail.refetch()} /> : detail.data
          ? <ResearchReport key={detail.data.id} report={detail.data} items={items} owner={owner}
            replay={() => save({ ...detail.data.settings, replay_of: detail.data.id })}
            replayError={run.isError && run.variables?.replay_of === current ? runError(run.error, t, true) : undefined}
            pending={run.isPending || prepare.isPending || !!locked} restore={settings => {
              customWindows.current = !!settings.train_bars;
              setDraft(toDraft(settings));
              form.current?.scrollIntoView?.({ block: "start" });
            }} />
          : <PlanPreview plan={plan} count={count} error={error} />}
    </div>
  </div>;
}

function Center({ owner }: { owner: string }) {
  const t = useT();
  const { snapshot, refresh, marketFailed } = useExchange();
  const catalog = useStrategyCatalog(owner);
  return <section className="demo-leaders strategy-center research">
    <div className="page-top">
      <h1>{t("专业量化回测", "Advanced backtests")}</h1>
      <div className="strategy-links">
        <Link className="outline" to="/data-center">{t("数据中心", "Data center")}<IconArrowUpRight size={16} /></Link>
        <Link className="outline" to="/strategies">{t("策略中心", "Strategies")}<IconArrowUpRight size={16} /></Link>
      </div>
    </div>
    <StrategyMonitor />
    {catalog.data && snapshot ? <Workspace catalog={catalog.data} owner={owner} snapshot={snapshot} />
      : <Loading retry={catalog.isError || marketFailed ? () => { void catalog.refetch(); refresh(); } : undefined} />}
  </section>;
}

export default function Research() {
  return <Protected>{wallet => <Center key={wallet.user.id} owner={wallet.user.id} />}</Protected>;
}
