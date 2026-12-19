import { useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { IconArrowUpRight, IconChartAreaLine, IconPlayerPlay, IconRefresh } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { api } from "../api/client";
import { CopyPlans, CopySetup } from "./CopyPlans";
import { useExchange } from "./data";
import { EquityCurve } from "./EquityCurve";
import { validAmount } from "./estimate";
import { amount, fmt, pairName, period, signed, tone, utc } from "./format";
import { localError, useT, type Translate } from "./language";
import { strategySummary, templateName } from "./strategyLabels";
import { AssetIcon, Loading } from "./ui";
import { Protected } from "./Wallet";
import type { Market, Portfolio, StrategySpec, Template } from "./types";
import "./leaders.css";
import "./strategies.css";

type Parameter = { type: "integer" | "number"; minimum: number; maximum: number; default?: number };
type Definition = { id: Template; params: Record<string, Parameter> };
type Catalog = { templates: Definition[]; symbols: string[]; interval: number; days: number; fee: string };
interface Result {
  initial: string; equity: number[]; return_pct: number; drawdown_pct: number; trades: number;
  position: string; start: number; end: number; interval: number; source: string;
}

const labels: Record<string, [string, string]> = {
  fast: ["快线周期", "Fast period"], slow: ["慢线周期", "Slow period"], period: ["指标周期", "Period"],
  signal: ["信号周期", "Signal period"], std_mult: ["标准差倍数", "Std. deviations"],
  oversold: ["超卖阈值", "Oversold"], overbought: ["超买阈值", "Overbought"],
  interval_bars: ["买入间隔（K 线数）", "Buy interval (bars)"], quantity: ["每次买入", "Buy size"],
};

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

function defaults(definition: Definition, market?: Market) {
  // Start with a modest lot and keep the user's size unchanged across price updates.
  const size = market && Number(market.price) > 0
    ? new Decimal(50).div(market.price).toDecimalPlaces(6, Decimal.ROUND_DOWN).toFixed() : "";
  return Object.fromEntries(Object.entries(definition.params).map(([key, rule]) =>
    [key, key === "quantity" ? size : String(rule.default ?? "")]));
}

function issue(definition: Definition, values: Record<string, string>, budget: string, t: Translate) {
  for (const [key, rule] of Object.entries(definition.params)) {
    const n = values[key];
    if (!validAmount(n, rule.type === "integer" ? 0 : 6) || Number(n) < rule.minimum || Number(n) > rule.maximum) {
      return t(...labels[key]) + " · " + amount(rule.minimum) + " – " + amount(rule.maximum)
        + (rule.type === "integer" ? t("（整数）", " (whole number)") : "");
    }
  }
  if (Number(values.fast) >= Number(values.slow)) return t("快线周期应小于慢线周期。", "Fast period must be shorter than slow.");
  if (Number(values.oversold) >= Number(values.overbought)) return t("超卖阈值应小于超买阈值。", "Oversold must be below overbought.");
  if (!validAmount(budget) || Number(budget) < 10) return t("策略预算至少为 10 USDT。", "Strategy budget must be at least 10 USDT.");
}

function Preview({ result, spec, start, disabled }: {
  result: Result; spec: StrategySpec; start: () => void; disabled: boolean;
}) {
  const t = useT();
  const { snapshot, portfolio, stale, busy, unavailable } = useExchange();
  const market = snapshot?.markets.find(m => m.symbol === spec.symbol);
  const expired = !!snapshot && snapshot.time >= result.end + result.interval;
  const insufficient = new Decimal(spec.budget).gt(portfolio?.risk?.spendable ?? portfolio?.available ?? "0");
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
    <button className="primary" onClick={start} disabled={disabled || insufficient || expired || !market?.open || stale || busy || unavailable}>
      <IconPlayerPlay size={17} />{t("启动模拟交易", "Start paper trading")}
    </button>
  </>;
}

function Builder({ catalog, markets, wallet, started }: {
  catalog: Catalog; markets: Market[]; wallet: Portfolio; started: () => void;
}) {
  const t = useT();
  const [symbol, setSymbol] = useState(catalog.symbols.includes("BTCUSDT") ? "BTCUSDT" : catalog.symbols[0]);
  const [template, setTemplate] = useState(catalog.templates[0].id);
  const definition = catalog.templates.find(row => row.id === template)!;
  const market = markets.find(m => m.symbol === symbol);
  const [values, setValues] = useState<Record<string, string>>(() => defaults(definition, market));
  const [budget, setBudget] = useState("1000");
  const [setup, setSetup] = useState(false);
  const preview = useRef<HTMLElement>(null);
  const params = Object.fromEntries(Object.entries(values).map(([key, value]) => [key, Number(value)]));
  const draft = { symbol, template, params, budget };
  const error = issue(definition, values, budget, t);
  // Keep the exact tested settings separate from edits. A pending response can
  // never authorize launching a different set of parameters.
  const [spec, setSpec] = useState<StrategySpec | undefined>(() => error ? undefined : draft);
  const changed = !!error || JSON.stringify(spec) !== JSON.stringify(draft);
  const test = useQuery({
    queryKey: ["exchange", "backtest", wallet.user.id, spec],
    queryFn: async ({ signal }) => (await api.post<Result>("/exchange/strategies/backtest", spec, {
      signal, timeout: 20000,
    })).data,
    enabled: !!spec, retry: false, refetchOnWindowFocus: false, staleTime: Infinity, gcTime: 0,
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (error || test.isFetching) return;
    if (changed) setSpec(draft);
    else void test.refetch();
    if (window.matchMedia?.("(max-width: 800px)").matches) preview.current?.scrollIntoView({ block: "start" });
  };
  return <div className="strategy-layout">
    <form className="panel strategy-form" onSubmit={submit}>
      <div className="strategy-market"><h2>{t("策略参数", "Parameters")}</h2>
        <button type="button" className="text-action" onClick={() => setValues(defaults(definition, market))}>
          <IconRefresh size={15} />{t("恢复默认参数", "Restore defaults")}</button></div>
      <label>{t("交易对", "Pair")}
        <select value={symbol} onChange={e => {
          const next = e.target.value;
          setSymbol(next);
          setValues({ ...values, quantity: defaults(definition, markets.find(m => m.symbol === next)).quantity });
        }}>
          {catalog.symbols.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
      </label>
      <label>{t("策略模板", "Template")}
        <select value={template} onChange={e => {
          const row = catalog.templates.find(item => item.id === e.target.value)!;
          setTemplate(row.id);
          setValues({ ...defaults(row, market), quantity: values.quantity });
        }}>
          {catalog.templates.map(row => <option key={row.id} value={row.id}>{templateName(row.id, t)}</option>)}
        </select>
      </label>
      <p>{explanation(template, t)}</p>
      <div className="strategy-parameters">
        {Object.entries(definition.params).map(([key, rule]) => <label key={key}>
          <span>{t(...labels[key])}{key === "quantity" && " · " + (market?.base ?? symbol)}</span>
          <input type="text" inputMode={rule.type === "integer" ? "numeric" : "decimal"} value={values[key]} maxLength={16}
            onChange={e => setValues({ ...values, [key]: e.target.value.trim() })} />
        </label>)}
        <label><span>{t("策略预算", "Strategy budget")} · USDT</span>
          <input inputMode="decimal" value={budget} maxLength={16} onChange={e => setBudget(e.target.value.trim())} />
        </label>
      </div>
      <div className="form-row">{t("交易可用", "Trading available")}<b>{amount((wallet.risk?.spendable ?? wallet.available))} USDT</b></div>
      {error && <p role="alert" className="down">{error}</p>}
      <button className="outline" disabled={!!error || test.isFetching}>
        <IconChartAreaLine size={18} />{test.isFetching ? t("回测中…", "Testing…") : t("运行回测", "Run backtest")}
      </button>
    </form>
    <section className="panel strategy-result" ref={preview} aria-busy={test.isFetching}>
      <div className="strategy-market"><h2>{t("回测结果", "Backtest results")}</h2>
        <small>{t("近 {days} 天", "Last {days} days").replace("{days}", String(catalog.days))} · {period(catalog.interval)} · {t("手续费", "Fee")} {amount(Number(catalog.fee) * 100)}%</small></div>
      {test.isError ? <p className="down" role="alert">{localError(test.error, t)}</p>
        : test.data && spec ? <>
          <Preview result={test.data} spec={spec} disabled={changed || test.isFetching} start={() => setSetup(true)} />
          {setup && <CopySetup origin="strategy" position={test.data.position} spec={spec} expires={test.data.end + test.data.interval}
            close={ok => { setSetup(false); if (ok) started(); }} />}
        </> : spec ? <Loading /> : <p>{t("请先填写参数并运行回测。", "Set the parameters and run a backtest.")}</p>}
    </section>
  </div>;
}

function Center({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const { snapshot, refresh, marketFailed } = useExchange();
  const mine = params.get("tab") === "mine";
  const plans = wallet.copies?.filter(p => p.origin === "strategy") ?? [];
  const catalog = useQuery({
    queryKey: ["exchange", "portfolio", "strategies", wallet.user.id],
    queryFn: async ({ signal }) => (await api.get<Catalog>("/exchange/strategies", { signal, timeout: 10000 })).data,
    enabled: !mine, staleTime: Infinity,
  });
  return <section className="demo-leaders strategy-center">
    <div className="page-top">
      <h1>{t("策略中心", "Strategies")}</h1>
      <Link className="outline" to="/copy-trading?tab=traders">{t("社区交易员", "Community traders")}<IconArrowUpRight size={16} /></Link>
    </div>
    <div className="category-tabs">
      <button aria-pressed={!mine} onClick={() => setParams({})}>{t("策略回测", "Backtest")}</button>
      <button aria-pressed={mine} onClick={() => setParams({ tab: "mine" })}>{t("我的策略", "My strategies")} ({plans.length})</button>
    </div>
    {mine ? <>
      <p className="strategy-hint">{t("启动后，策略随本机服务运行。运行中的策略可用公开别名入驻社区，供其他用户跟单。",
        "Strategies run with the local service. Publish a running strategy under an alias so other users can copy it.")}</p>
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
