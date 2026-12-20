import { useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { hashKey, useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconChartAreaLine, IconPlayerPlay, IconRefresh } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { CopyPlans, CopySetup } from "./CopyPlans";
import { useExchange } from "./data";
import { EquityCurve } from "./EquityCurve";
import { amount, fmt, pairName, period, signed, tone, utc } from "./format";
import { localError, useT, type Translate } from "./language";
import { defaults, labels, parseInputs, sample, type Inputs } from "./strategyInputs";
import { type Catalog, useStrategyCatalog } from "./useStrategyCatalog";
import { strategySummary, templateName } from "./strategyLabels";
import { AssetIcon, Loading } from "./ui";
import { Protected } from "./Wallet";
import { Workshop, useScan } from "./Workshop";
import type { Market, Portfolio, StrategySpec, Template } from "./types";
import "./leaders.css";
import "./strategies.css";
import { StrategyVersions, type CandidateEditor } from "./StrategyVersions";
import { automationText } from "./locales/automation";

interface Result {
  initial: string; equity: number[]; return_pct: number; drawdown_pct: number; trades: number;
  position: string; start: number; end: number; interval: number; source: string;
}

function explanation(template: Template, t: Translate) {
  switch (template) {
    case "sma_cross": return t("快线上穿慢线时买入，下穿时卖出全部持仓。",
      "Buy when the fast average crosses above the slow average. Sell on the opposite cross.");
    case "macd_cross": return t("MACD 线上穿信号线时买入，下穿时卖出全部持仓。",
      "Buy when MACD crosses above its signal line. Sell on the opposite cross.");
    case "rsi_reversion": return t("RSI 低于超卖阈值时买入，高于超买阈值时卖出。",
      "Buy below the oversold RSI level. Sell above the overbought level.");
    case "bollinger_breakout": return t("收盘价突破上轨时买入，跌破中轨时卖出。",
      "Buy on a close above the upper band. Sell below the middle band.");
    case "dca": return t("每隔指定数量的 K 线买入固定数量，直到预算不足。此模板不发出卖出信号。",
      "Buy a fixed quantity every N bars until funds run low. This template has no sell signal.");
  }
}

function Preview({ result, spec, start, disabled, candidate }: {
  result: Result; spec: StrategySpec; start: () => void; disabled: boolean; candidate?: CandidateEditor;
}) {
  const t = useT();
  const { snapshot, portfolio, stale, busy, unavailable } = useExchange();
  const market = snapshot?.markets.find(m => m.symbol === spec.symbol);
  const expired = !!snapshot && snapshot.time >= result.end + result.interval;
  const insufficient = !candidate && new Decimal(spec.budget).gt(portfolio?.risk?.spendable ?? portfolio?.available ?? "0");
  return <>
    <div className="strategy-market">
      {market && <AssetIcon market={market} size={36} />}
      <div><h2>{market ? pairName(market) : spec.symbol}</h2>
        <p>{strategySummary(spec.template, spec.params, t)} · {period(result.interval)}</p></div>
      <strong className={tone(result.return_pct)}>{signed(result.return_pct)}%</strong>
    </div>
    <dl className="strategy-stats">
      <div><dt>{t("期末权益", "Ending equity")} · USDT</dt><dd>{fmt(result.equity[result.equity.length - 1], 4)}</dd></div>
      <div><dt>{t("最大回撤", "Max drawdown")}</dt><dd>{fmt(result.drawdown_pct, 4)}%</dd></div>
      <div><dt>{t("成交笔数", "Trades")}</dt><dd>{result.trades}</dd></div>
      <div><dt>{t("期末持仓", "Ending position")}</dt><dd>{amount(result.position)} {market?.base}</dd></div>
    </dl>
    <div className="strategy-equity">
      <div className="form-row"><span>{t("模拟权益曲线", "Practice equity")} · USDT</span>
        <b>{amount(result.initial)} → {fmt(result.equity[result.equity.length - 1], 4)}</b></div>
      <EquityCurve values={result.equity} start={result.start} interval={result.interval} />
      <div className="form-row"><time>{utc(result.start, true).slice(0, 16)}</time>
        <time>{utc(result.end, true).slice(0, 16)} UTC</time></div>
    </div>
    <p>{result.source === "public" ? "Binance Spot" : t("模拟行情", "Synthetic")} · {t(
      "回测按收盘价撮合，不计滑点。自动交易使用实时模拟盘口，成交价与回测可能不同。",
      "The backtest fills at closing prices without slippage. Automatic orders use the current practice book and may fill at different prices.")}</p>
    {disabled ? <p role="status">{t("参数已更改，请重新回测后启动。", "Settings changed. Backtest again before starting.")}</p>
      : expired ? <p role="status">{t("已有新收盘价，请重新回测。", "A new bar has closed. Run the backtest again.")}</p>
      : insufficient ? <p role="status">{t("可用练习金不足，请减少预算。", "Not enough practice funds. Reduce the budget.")}</p>
      : (!market?.open || stale) && <p role="status">{t("等待有效报价", "Waiting for a quote")}</p>}
    {candidate ? <button className="primary" onClick={() => candidate.save(spec)}
      disabled={disabled || expired || candidate.disabled || busy || unavailable ||
        (spec.template === candidate.base.template && hashKey([spec.params]) === hashKey([candidate.base.params]))}>
      {automationText(t)("save")}</button> :
      <button className="primary" onClick={start} disabled={disabled || insufficient || expired || !market?.open || stale || busy || unavailable}>
        <IconPlayerPlay size={17} />{t("启动模拟交易", "Start paper trading")}
      </button>}
  </>;
}

function Builder({ catalog, markets, wallet, started, candidate }: {
  catalog: Catalog; markets: Market[]; wallet: Portfolio; started?: () => void; candidate?: CandidateEditor;
}) {
  const t = useT();
  const [search, setSearch] = useSearchParams();
  const workshop = search.get("tab") === "workshop";
  // Research and the assistant can seed the form only. Validation, fresh 4h replay
  // and explicit funding confirmation still apply to this single market.
  const state = useLocation().state as { owner: string; draft?: StrategySpec } | null;
  const seed = candidate ? { ...candidate.base, budget: new Decimal(candidate.base.budget).toFixed() }
    : state?.owner === wallet.user.id ? state.draft : undefined;
  const initial = seed && catalog.symbols.includes(seed.symbol) && catalog.templates.some(row =>
    row.id === seed.template && Object.keys(row.params).every(k => Number.isFinite(seed.params?.[k])))
    && typeof seed.budget === "string" ? seed : undefined;
  const [symbol, setSymbol] = useState(initial?.symbol ?? (catalog.symbols.includes("BTCUSDT") ? "BTCUSDT" : catalog.symbols[0]));
  const [template, setTemplate] = useState(initial?.template ?? catalog.templates[0].id);
  const definition = catalog.templates.find(row => row.id === template)!;
  const market = markets.find(m => m.symbol === symbol);
  const [values, setValues] = useState<Inputs>(() => initial
    ? Object.fromEntries(Object.keys(definition.params).map(k => [k, String(initial.params[k])]))
    : defaults(definition, market));
  const [series, setSeries] = useState<Inputs>();
  const fields = workshop ? series ?? sample(definition, values) : values;
  const [budget, setBudget] = useState(initial?.budget ?? "1000");
  const [setup, setSetup] = useState(false);
  const preview = useRef<HTMLElement>(null);
  const { params, grid, count, error } = parseInputs(definition, fields, budget, t, workshop ? {
    limit: catalog.scan_limit,
    repeat: t("同一参数的候选值不能重复。", "Use distinct candidates for each parameter."),
    limits: t("请调整组合数量", "Adjust the combination count"),
  } : undefined);
  const draft = { symbol, template, params, budget };
  const scan = useScan(wallet.user.id, workshop && !error ? { ...draft, grid } : undefined);
  // Keep the exact tested settings separate from edits. A pending response can
  // never authorize launching a different set of parameters.
  const [spec, setSpec] = useState<StrategySpec | undefined>(() => error || workshop ? undefined : draft);
  const [revision, setRevision] = useState(0);
  const changed = !!error || hashKey([spec]) !== hashKey([draft]);
  const test = useQuery({
    queryKey: ["exchange", "backtest", wallet.user.id, spec, revision],
    queryFn: async ({ signal }) => (await api.post<Result>("/exchange/strategies/backtest", spec, {
      signal, timeout: 20000,
    })).data,
    enabled: !!spec && !workshop, retry: false, refetchOnWindowFocus: false, staleTime: Infinity, gcTime: 0,
  });
  const pending = workshop ? scan.query.isFetching : test.isFetching;
  const apply = (candidate: StrategySpec["params"]) => {
    const next = Object.fromEntries(Object.keys(definition.params).map(k => [k, candidate[k]]));
    setValues(Object.fromEntries(Object.entries(next).map(([k, v]) => [k, String(v)])));
    setSpec({ ...draft, params: next });
    setRevision(r => r + 1); // Even an unchanged candidate needs the latest closed window.
    setSetup(false);
    setSearch({});
    preview.current?.scrollIntoView?.({ block: "start" });
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (error || pending) return;
    if (workshop) scan.submit();
    else if (changed) setSpec(draft);
    else void test.refetch();
    if (window.matchMedia?.("(max-width: 800px)").matches) preview.current?.scrollIntoView({ block: "start" });
  };
  return <div className="strategy-layout">
    <form className={"panel strategy-form" + (workshop ? " strategy-scan" : "")} onSubmit={submit}>
      <div className="strategy-market"><h2>{t("策略参数", "Parameters")}</h2>
        <button type="button" className="text-action" onClick={() => { setSeries(undefined); setValues(defaults(definition, market)); }}>
          <IconRefresh size={15} />{t("恢复默认参数", "Restore defaults")}</button></div>
      <label>{t("交易对", "Pair")}
        <select value={symbol} disabled={!!candidate} onChange={e => {
          const next = e.target.value;
          setSymbol(next);
          setSeries(undefined);
          setValues({ ...values, quantity: defaults(definition, markets.find(m => m.symbol === next)).quantity });
        }}>
          {catalog.symbols.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
      </label>
      <label>{t("策略模板", "Template")}
        <select value={template} onChange={e => {
          const row = catalog.templates.find(item => item.id === e.target.value)!;
          setTemplate(row.id);
          setSeries(undefined);
          setValues({ ...defaults(row, market), quantity: values.quantity });
        }}>
          {catalog.templates.map(row => <option key={row.id} value={row.id}>{templateName(row.id, t)}</option>)}
        </select>
      </label>
      <p>{explanation(template, t)}</p>
      {workshop && <p>{t("用逗号分隔候选值，例如 8, 10, 12。多个参数会交叉组合。",
      "Separate candidates with commas, e.g. 8, 10, 12. Each combination is tested.")}</p>}
      <div className="strategy-parameters">
        {Object.entries(definition.params).map(([key, rule]) => <label key={key}>
          <span>{t(...labels[key])}{key === "quantity" && " · " + (market?.base ?? symbol)}</span>
          <input type="text" inputMode={workshop ? "text" : rule.type === "integer" ? "numeric" : "decimal"}
            value={fields[key]} maxLength={workshop ? 420 : 16} onChange={e => {
              if (workshop) setSeries({ ...fields, [key]: e.target.value });
              else { setSeries(undefined); setValues({ ...values, [key]: e.target.value.trim() }); }
            }} />
        </label>)}
        <label><span>{t("策略预算", "Strategy budget")} · USDT</span>
          <input inputMode="decimal" value={budget} disabled={!!candidate} maxLength={16} onChange={e => setBudget(e.target.value.trim())} />
        </label>
      </div>
      <div className="form-row">{t("交易可用", "Trading available")}<b>{amount((wallet.risk?.spendable ?? wallet.available))} USDT</b></div>
      {workshop && <div className="form-row">{t("参数组合", "Combinations")}<b>{error ? "—" : count} / {catalog.scan_limit}</b></div>}
      {error && <p role="alert" className="down">{error}</p>}
      <button className={workshop ? "primary" : "outline"} disabled={!!error || pending}>
        <IconChartAreaLine size={18} />{workshop ? pending ? t("扫描中…", "Scanning…") : t("扫描参数", "Run scan")
          : pending ? t("回测中…", "Testing…") : t("运行回测", "Run backtest")}
      </button>
    </form>
    <section className="panel strategy-result" ref={preview} aria-busy={pending}>
      <div className="strategy-market"><h2>{workshop ? t("对比回测", "Compare backtests") : t("回测结果", "Backtest results")}</h2>
        <small>{t("近 {days} 天", "Last {days} days").replace("{days}", String(catalog.days))} · {period(catalog.interval)} · {t("手续费", "Fee")} {amount(Number(catalog.fee) * 100)}%</small></div>
      {workshop ? <Workshop scan={scan} apply={apply} /> : test.isError ? <p className="down" role="alert">{localError(test.error, t)}</p>
        : test.data && spec ? <>
          <Preview result={test.data} spec={spec} candidate={candidate} disabled={changed || test.isFetching} start={() => setSetup(true)} />
          {!candidate && setup && <CopySetup origin="strategy" position={test.data.position} spec={spec} expires={test.data.end + test.data.interval}
            close={ok => { setSetup(false); if (ok) started?.(); }} />}
        </> : spec ? <Loading /> : <p>{t("请先填写参数并运行回测。", "Set the parameters and run a backtest.")}</p>}
    </section>
  </div>;
}

function Center({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const { snapshot, refresh, marketFailed } = useExchange();
  const mine = params.get("tab") === "mine";
  const workshop = params.get("tab") === "workshop";
  const plans = wallet.copies?.filter(p => p.origin === "strategy") ?? [];
  const publicPlans = plans.filter(p => p.publication_id && p.status === "RUNNING");
  const versions = params.get("tab") === "versions";
  const selected = params.get("plan") || plans[0]?.id;
  const catalog = useStrategyCatalog(wallet.user.id, !mine);
  const w = automationText(t);
  return <section className="demo-leaders strategy-center">
    <div className="page-top">
      <h1>{t("策略中心", "Strategies")}</h1>
      <div className="strategy-links">
        <Link className="outline" to="/research">{t("专业量化回测", "Advanced backtests")}<IconArrowUpRight size={16} /></Link>
        <Link className="outline" to="/bots">{t("网格与定投", "Grid & DCA")}<IconArrowUpRight size={16} /></Link>
        <Link className="outline" to="/copy-trading?tab=traders">{t("社区交易员", "Community traders")}<IconArrowUpRight size={16} /></Link>
      </div>
    </div>
    <div className="category-tabs">
      <button aria-pressed={!mine && !workshop && !versions} onClick={() => setParams({})}>{t("策略回测", "Backtest")}</button>
      <button aria-pressed={workshop} onClick={() => setParams({ tab: "workshop" })}>{t("策略工坊", "Strategy lab")}</button>
      <button aria-pressed={mine} onClick={() => setParams({ tab: "mine" })}>{t("我的策略", "My strategies")} ({plans.length})</button>
      <button aria-pressed={versions} onClick={() => setParams({ tab: "versions" })}>{w("versions")}</button>
    </div>
    {versions ? <>
      {!!plans.length && <label className="strategy-picker">{w("choose")}
        <select value={selected} onChange={e => setParams({ tab: "versions", plan: e.target.value })}>
          {selected && !plans.some(p => p.id === selected) && <option value={selected}>{selected.slice(0, 8)}</option>}
          {plans.map(p => <option key={p.id} value={p.id}>{p.symbol} · {p.template && templateName(p.template, t)} · {p.id.slice(0, 8)}</option>)}
        </select>
      </label>}
      {selected ? <StrategyVersions key={selected} id={selected} user={wallet.user}
        editor={options => catalog.data && snapshot ?
          <Builder key={selected} catalog={catalog.data} markets={snapshot.markets} wallet={wallet} candidate={options} /> :
          <Loading retry={catalog.isError || marketFailed ? () => { void catalog.refetch(); refresh(); } : undefined} />} />
        : <div className="empty panel"><p>{w("createFirst")}</p>
          <button className="primary" onClick={() => setParams({})}>{t("策略回测", "Backtest")}</button></div>}
    </> : mine ? <>
      <p className="strategy-hint">{t("启动后，策略随本机服务运行。运行中的策略可用公开别名入驻社区，供其他用户跟单。",
        "Strategies run with the local service. Publish a running strategy under an alias so other users can copy it.")}</p>
      {publicPlans.length > 0 && <div className="strategy-links strategy-hint">
        {publicPlans.map(p =>
          <Link className="outline" key={p.id} to={"/social?strategy=" + p.publication_id}
            style={{ maxWidth: "100%", whiteSpace: "normal", overflowWrap: "anywhere" }}>
            {t("分享策略", "Share strategy")} · {p.alias}<IconArrowUpRight size={16} />
          </Link>)}
      </div>}
      {plans.length ? <CopyPlans plans={plans} /> : <div className="empty panel">
        <p>{t("还没有运行中的策略。", "You have no active strategies.")}</p>
        <button className="primary" onClick={() => setParams({})}>{t("策略回测", "Backtest")}</button>
      </div>}
    </> : catalog.data && snapshot ? <Builder catalog={catalog.data} markets={snapshot.markets} wallet={wallet}
      started={() => setParams({ tab: "mine" })} /> :
      <Loading retry={catalog.isError || marketFailed ? () => { void catalog.refetch(); refresh(); } : undefined} />}
  </section>;
}

export default function Strategies() {
  return <Protected>{wallet => <Center key={wallet.user.id} wallet={wallet} />}</Protected>;
}
