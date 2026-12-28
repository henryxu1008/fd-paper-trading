import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { IconArrowUpRight, IconDownload, IconRefresh } from "@tabler/icons-react";
import { downloadBlob } from "./CsvButton";
import { amount, fmt, signed, tone, utc } from "./format";
import { type Translate, useT } from "./language";
import { ResearchCurve } from "./ResearchCurve";
import { DeviationTable, Optimization, TradeHistory } from "./ResearchTables";
import { ResearchChecks } from "./ResearchWorkbench";
import { ResearchValidation } from "./ResearchValidation";
import { barsPerDay, curveCsv, reportLabel, toPaper, validationMode, type Report, type Settings, type Stats, type Summary } from "./researchModel";
import { templateName } from "./strategyLabels";
import { labels } from "./strategyInputs";

function statsRows(t: Translate): [keyof Stats, string][] {
  return [
    ["return_pct", t("收益率", "Return")], ["benchmark_pct", t("等权持有", "Equal-weight hold")],
    ["excess_pct", t("超额收益", "Excess return")], ["drawdown_pct", t("最大回撤", "Max drawdown")],
    ["annualized_pct", t("年化收益率", "Annualized return")], ["sharpe", t("夏普比率", "Sharpe")],
    ["sortino", t("索提诺比率", "Sortino")], ["calmar", t("卡玛比率", "Calmar")],
    ["win_rate_pct", t("胜率", "Win rate")], ["profit_factor", t("盈利因子", "Profit factor")],
    ["initial", t("期初权益", "Initial equity")], ["final", t("期末权益", "Ending equity")],
    ["fees", t("手续费", "Fee")], ["slippage", t("滑点", "Slippage")],
    ["trade_count", t("成交笔数", "Trades")], ["partial", t("部分成交", "Partial fills")],
    ["rejected", t("拒单", "Rejected")],
  ];
}

function stat(stats: Stats, key: keyof Stats) {
  const n = stats[key];
  if (n == null) return "—";
  if (key.endsWith("_pct")) return fmt(n) + "%";
  if (key === "fees" || key === "slippage") return fmt(n, 6, true);
  return fmt(n, key === "trade_count" || key === "rejected" || key === "partial" ? 0 : 2);
}

function Monthly({ report }: { report: Report }) {
  const t = useT();
  const [metric, setMetric] = useState<"return_pct" | "benchmark_pct" | "drawdown_pct">("return_pct");
  const monthly = report.result.monthly;
  const scale = Math.max(0.01, ...monthly.map(m => Math.abs(m[metric])));
  return <>
    <div className="strategy-market">
      <h2>{t("月度表现", "Monthly results")}</h2>
      <div className="research-options">
        <button aria-pressed={metric === "return_pct"} onClick={() => setMetric("return_pct")}>{t("收益率", "Return")}</button>
        <button aria-pressed={metric === "benchmark_pct"} onClick={() => setMetric("benchmark_pct")}>{t("基准", "Benchmark")}</button>
        <button aria-pressed={metric === "drawdown_pct"} onClick={() => setMetric("drawdown_pct")}>{t("最大回撤", "Max drawdown")}</button>
      </div>
    </div>
    <dl className="research-months">
      {monthly.map(row => {
        const value = row[metric];
        const color = !value ? "var(--raised)" : (value < 0 || metric === "drawdown_pct" ? "#ff6073" : "#0ecb81")
          + Math.round(18 + Math.abs(value) / scale * 84).toString(16);
        return <div key={row.month} style={{ backgroundColor: color }}>
          <dt>{row.month}</dt><dd>{metric === "drawdown_pct" ? fmt(value) : signed(value)}%</dd>
        </div>;
      })}
    </dl>
  </>;
}

function evaluatedFrom(s: Settings) {
  return utc(Date.parse(s.start) / 1000 + s.train_bars * 86400 / barsPerDay[s.timeframe], true).slice(0, 16);
}

function description(row: Report | Summary, t: Translate) {
  const s = row.settings;
  const mode = validationMode(s);
  const templates = [s.template, ...(s.companions ?? []).map(m => m.template)];
  return <div className="research-description">
    <p>{templates.map(m => templateName(m, t)).join(" + ")} · {s.symbols.join(" / ")} · {s.timeframe} · {s.start} → {s.end} UTC</p>
    {!!s.train_bars && <p>{t("样本外起点", "First test bar")} · {evaluatedFrom(s)} UTC</p>}
    <p>{s.train_bars ? (mode === "holdout" ? t("单次样本外", "Holdout") : t("滚动样本外", "Walk-forward"))
      + " " + s.train_bars + "/" + s.test_bars : t("样本内", "In-sample")}
      {" · "}{t("手续费", "Fee")} {s.fee_bps} bp · {t("滑点", "Slippage")} {s.slippage_bps} bp · {t("成交延迟（根）", "Fill delay (bars)")} {s.delay_bars}
      {" · "}{t("成交量上限", "Volume cap")} {s.participation_pct}%</p>
    <p>{row.source === "local_synthetic" ? t("模拟行情", "Synthetic") : row.source}
      {" · v"}{row.version} · <code title={row.fingerprint}>{row.fingerprint.slice(0, 12)}</code></p>
  </div>;
}

function Comparison({ report, items }: { report: Report; items: Summary[] }) {
  const t = useT();
  const [id, setId] = useState("");
  const compared = items.find(x => x.id === id);
  return <>
    <label className="research-select">{t("对比报告", "Compare report")}
      <select value={id} onChange={e => setId(e.target.value)}>
        <option value="">{t("不对比", "None")}</option>
        {items.filter(x => x.id !== report.id).map(x => <option value={x.id} key={x.id}>
          {reportLabel(x)}
        </option>)}
      </select>
    </label>
    {compared && <div className="research-compare">
      <strong>{t("下方第二行显示对比值", "Second line shows the comparison")}</strong>
      {description(compared, t)}
      {evaluatedFrom(compared.settings) !== evaluatedFrom(report.settings) &&
        <p className="gold">{t("两份报告的评估起点不同。", "The evaluation periods start at different times.")}</p>}
      {(["fee_bps", "slippage_bps", "delay_bars", "participation_pct"] as const)
        .some(k => compared.settings[k] !== report.settings[k]) &&
        <p className="gold">{t("两份报告的成交假设不同。", "The execution assumptions differ.")}</p>}
      {compared.fingerprint !== report.fingerprint && <p className="gold">{t("数据指纹不同，请核对区间和行情来源。", "Data fingerprints differ. Check dates and sources.")}</p>}
    </div>}
    <dl className="strategy-stats research-stats">
      {statsRows(t).map(([key, label]) => <div key={key}>
        <dt>{label}</dt>
        <dd>{stat(report.result.stats, key)}</dd>
        {compared && <dd className="research-baseline">{stat(compared.stats, key)}</dd>}
      </div>)}
    </dl>
    <p>{t("金额单位为 USDT。不足 30 天不显示年化收益，无法计算的指标以横线表示。",
      "Amounts in USDT. Annualized return requires 30 days. Dashes indicate undefined metrics.")}</p>
  </>;
}

function Transfer({ report, owner }: { report: Report; owner: string }) {
  const t = useT();
  const [symbol, setSymbol] = useState(report.settings.symbols[0]);
  const spec = toPaper(report, symbol);
  return <section className="panel strategy-result">
    <div className="strategy-market">
      <h2>{t("转模拟交易", "Move to paper trading")}</h2>
      <select aria-label={t("模拟交易对", "Paper trading pair")} value={symbol} onChange={e => setSymbol(e.target.value)}>
        {report.settings.symbols.map(s => <option key={s}>{s}</option>)}
      </select>
    </div>
    <p>{t("选择一个品种，带入所选参数和该品种预算。策略中心会按标准成本重新回测 4 小时策略，确认后才启动。",
      "Choose one pair to transfer its budget and parameters. Strategies reruns a 4h backtest with standard costs. Starting requires confirmation.")}</p>
    {validationMode(report.settings) === "rolling" && <p>{t("滚动报告使用最后训练窗口选出的参数。", "Walk-forward reports use the final training window’s selection.")}</p>}
    {Number(spec.budget) < 10 && <p className="gold">{t("策略预算至少为 10 USDT。", "Strategy budget must be at least 10 USDT.")}</p>}
    <dl className="strategy-stats">
      {Object.entries(spec.params).map(([k, v]) => <div key={k}><dt>{t(...labels[k])}</dt><dd>{amount(v)}</dd></div>)}
      <div><dt>{t("策略预算", "Strategy budget")}</dt><dd>{spec.budget} USDT</dd></div>
    </dl>
    <Link to="/strategies" state={{ owner, draft: spec }} className="primary">
      {t("带入策略中心", "Open in Strategies")}<IconArrowUpRight size={16} />
    </Link>
  </section>;
}

export function ResearchReport({ report, owner, items, restore, replay, replayError, pending }: {
  report: Report; owner: string; items: Summary[]; restore: (settings: Settings) => void; pending: boolean;
  replay: () => void; replayError?: ReactNode;
}) {
  const t = useT();
  const [tab, setTab] = useState(0);
  const [active, setActive] = useState(0);
  const { stats, curve, members, dataset, engine } = report.result;
  const parent = report.settings.replay_of;
  const version = parent && items.find(row => row.id === parent)?.version;
  const name = "research-" + report.id;
  return <>
    <section className="panel strategy-result">
      <div className="strategy-market">
        <h2>{report.settings.train_bars ? t("样本外结果", "Out-of-sample results") : t("样本内结果", "In-sample results")}</h2>
        <strong className={tone(stats.return_pct)}>{signed(stats.return_pct)}%</strong>
      </div>
      {description(report, t)}
      {parent && <p className="gold">{t("复算来源", "Replay source")} · {version ? "v" + version : parent}</p>}
      <ResearchChecks report={report} />
      <details className="research-data">
        <summary>{t("数据版本", "Data version")}{engine && " · " + t("引擎", "Engine") + " " + engine}</summary>
        <code>{report.fingerprint}</code>
        {dataset?.map(item => <div key={item.symbol}>
          <b>{item.symbol} · {item.revisions?.length ? item.revisions.map(v => "v" + v).join(", ")
            : item.revision ? "v" + item.revision : t("无批次记录", "No batch recorded")}</b>
          <code>{item.fingerprint}</code>
          {item.provenance_fingerprint && <>
            <small>{t("逐根采集批次与时间指纹", "Per-bar batch and collection time fingerprint")}</small>
            <code>{item.provenance_fingerprint}</code>
          </>}
        </div>)}
      </details>
      <p>{t("固定数据复算仅使用原报告的行情缓存、参数与成本，按当前引擎生成新报告。复用设置可修改参数。",
        "Replay saves a new report with the current engine and the original cached prices, parameters and costs. Reuse settings to make edits.")}</p>
      <div className="research-actions">
        <button className="outline" disabled={pending} onClick={replay}>
          <IconRefresh size={15} />{t("固定数据复算", "Replay fixed data")}</button>
        <button className="outline" disabled={pending} onClick={() => restore(report.settings)}>
          <IconRefresh size={15} />{t("复用设置", "Reuse settings")}</button>
        <button className="outline" onClick={() => downloadBlob(
          new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }), name + ".json")}>
          <IconDownload size={15} />{t("完整报告", "Full report")} JSON</button>
        <button className="outline" onClick={() => downloadBlob(
          new Blob([curveCsv(curve)], { type: "text/csv;charset=utf-8" }), name + ".csv")}>
          <IconDownload size={15} />{t("权益曲线", "Equity curve")} CSV</button>
      </div>
      {replayError && <p className="down" role="alert">{replayError}</p>}
      <ResearchValidation members={members} active={active} select={setActive} />
      <div className="category-tabs">
        {[t("表现与对比", "Performance"), t("参数优化", "Optimization"), t("回测成交", "Backtest fills"), t("成交偏差", "Fill deviation")]
          .map((label, i) => <button key={label} aria-pressed={i === tab} onClick={() => setTab(i)}>{label}</button>)}
      </div>
      {tab === 0 && <>
        <ResearchCurve points={curve} />
        <Comparison report={report} items={items} />
        <Monthly report={report} />
      </>}
      {tab === 1 && <Optimization selection={members?.[active] ?? report.result} />}
      {tab === 2 && <TradeHistory report={report} />}
      {tab === 3 && <DeviationTable owner={owner} id={report.id} />}
    </section>
    {!report.settings.companions?.length && <Transfer report={report} owner={owner} />}
  </>;
}
