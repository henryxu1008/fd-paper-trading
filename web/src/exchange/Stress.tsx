import { useState } from "react";
import { Link } from "react-router-dom";
import { hashKey, useQuery } from "@tanstack/react-query";
import { IconArrowRight, IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { amount, fmt, signed, tone, utc } from "./format";
import { categoryLabel, localError, useT } from "./language";
import type { Category, Portfolio } from "./types";
import { Protected, Table } from "./Wallet";
import { PortfolioMargin, type RiskSnapshot } from "./PortfolioMargin";
import "./stress.css";

interface Scenario {
  shock_pct: string;
  overrides: Record<string, string>;
}

interface Exposure {
  symbol: string; category: Category; mark: string; projected: string; fresh: boolean; open: boolean;
  spot: string; long: string; short: string; plans: string; options: string;
  linear_net?: string; gross?: string; option_notional?: string; stress_reserve?: string;
  shock_pct: string; change: string; warnings: number; breaches: number;
}

interface Report extends RiskSnapshot {
  time: number; sequence: number; equity: string; projected: string; change: string;
  changes: Record<"spot" | "futures" | "options" | "copy_value", string>;
  rows: Exposure[];
}

const valid = (v: string) => /^[+-]?(?:0|[1-9]\d?)(?:\.\d{1,2})?$/.test(v);
const preset = (shock_pct: string): Scenario => ({ shock_pct, overrides: {} });
const initial = preset("-10");
const delta = (v: string) => (Number(v) > 0 ? "+" : "") + amount(v);

function Impact({ data }: { data: Report }) {
  const t = useT();
  const changes = [
    [t("现货", "Spot"), data.changes.spot],
    [t("永续合约", "Perpetuals"), data.changes.futures],
    [t("期权", "Options"), data.changes.options],
    [t("计划持仓", "Plan positions"), data.changes.copy_value],
  ];
  const largest = Math.max(...changes.map(([, v]) => Math.abs(Number(v))));
  return <section className="panel stress-impact" aria-live="polite">
    <div>
      <div className="stress-asof">{utc(data.time, true)} UTC · #{data.sequence}</div>
      <dl>
        <div><dt>{t("当前权益", "Current equity")}</dt><dd>{amount(data.equity)}</dd></div>
        <div><dt>{t("情景权益", "Scenario equity")}</dt><dd>{amount(data.projected)}</dd></div>
        <div><dt>{t("权益变化", "Equity change")}</dt>
          <dd className={tone(data.change)}>{delta(data.change)}
            {Number(data.equity) > 0 && <small>{signed(Number(data.change) * 100 / Number(data.equity))}%</small>}
          </dd>
        </div>
      </dl>
    </div>
    <div className="stress-attribution">
      <h3>{t("损益贡献", "P&L contribution")} · USDT</h3>
      {changes.map(([label, v]) => <div key={label}><span>{label}</span>
        <div className="stress-track" aria-hidden>
          <i className={tone(v)} style={{ width: (largest ? 50 * Math.abs(Number(v)) / largest : 0) + "%" }} />
        </div>
        <b className={tone(v)}>{delta(v)}</b>
      </div>)}
    </div>
  </section>;
}

function MarginRisk({ data }: { data: Report }) {
  const t = useT();
  const stale = data.rows.filter(row => !row.fresh || !row.open).map(row => row.symbol);
  const cross = data.projected_cross;
  const breaches = data.rows.reduce((sum, row) => sum + row.breaches, 0);
  const warnings = data.rows.reduce((sum, row) => sum + row.warnings, 0);
  return <>
    {!!stale.length && <p className="gold" role="status">{stale.join(" · ")} · {t("休市或报价失效，沿用最后标记价。", "Closed or stale. Last marks used.")}</p>}
    {cross && data.cross && <div className="panel stress-margin">
      <span>{t("全仓风险率", "Cross risk")} <b>{fmt(data.cross.ratio)}% → {fmt(cross.ratio)}%</b></span>
      <span>{t("情景全仓权益", "Scenario cross equity")} <b>{amount(cross.equity)}</b></span>
      <span>{t("维持保证金", "Maintenance margin")} <b>{amount(cross.maintenance)}</b></span>
      {(cross.exiting || cross.breach || cross.warning) &&
        <strong className={cross.exiting || cross.breach ? "down" : "gold"} role="status">
          {cross.exiting ? t("全仓强平执行中", "Cross liquidation in progress")
            : cross.breach ? t("全仓触及强平线", "Cross liquidation threshold reached")
              : t("全仓风险率达到 80%", "Cross risk reached 80%")}
        </strong>}
    </div>}
    {!!(breaches + warnings) && <p role="status" className="stress-isolated">
      {!!breaches && <strong className="down">{t("逐仓触线或强平中", "Isolated at liquidation or exiting")} · {breaches}</strong>}
      {!!warnings && <strong className="gold">{t("逐仓风险率达到 80%", "Isolated risk reached 80%")} · {warnings}</strong>}
    </p>}
  </>;
}

function ExposureTable({ rows, draft, setDraft }: {
  rows: Exposure[]; draft: Scenario; setDraft: (draft: Scenario) => void;
}) {
  const t = useT();
  function override(symbol: string, value: string) {
    const overrides = { ...draft.overrides };
    if (value) overrides[symbol] = value;
    else delete overrides[symbol];
    setDraft({ ...draft, overrides });
  }
  return <section className="panel stress-exposures">
    <header><h2>{t("分品种敞口", "Exposure by instrument")} · USDT</h2>
      <p>{t("多空按当前名义金额分别统计。单独填写涨跌幅可替换统一值，留空则跟随统一值。",
        "Longs and shorts use current notional. Override a move per instrument or leave blank to use the common move.")}</p>
    </header>
    {rows.length ? <Table columns={[
      t("交易对", "Symbol"), t("现货市值", "Spot value"), t("计划持仓", "Plan positions"),
      t("永续多仓", "Perp long"), t("永续空仓", "Perp short"), t("期权内在价值", "Option intrinsic value"),
      t("单独涨跌幅 (%)", "Override (%)"), t("标记价 → 情景价", "Mark → scenario"), t("损益贡献", "P&L contribution"),
    ]} rows={rows.map(row => ({
      key: row.symbol,
      cells: [
        <div className="stress-name"><b>{row.symbol}</b> <small>{t(...categoryLabel[row.category])}</small>
          {row.gross && <small>{t("总敞口", "Gross")} {amount(row.gross)} · {t("线性净敞口", "Linear net")} {amount(row.linear_net)}</small>}
          {Number(row.stress_reserve) > 0 && <small>{t("全仓压力缓冲", "Cross stress buffer")} {amount(row.stress_reserve)}</small>}
          {!!row.breaches && <small className="down">{t("逐仓触线或强平中", "Isolated at liquidation or exiting")} ×{row.breaches}</small>}
          {!!row.warnings && <small className="gold">{t("逐仓风险率达到 80%", "Isolated risk reached 80%")} ×{row.warnings}</small>}
        </div>,
        amount(row.spot), amount(row.plans), amount(row.long), amount(row.short),
        <div className="stress-name">{amount(row.options)}
          {Number(row.option_notional) > 0 && <small>{t("标的名义金额", "Underlying notional")} {amount(row.option_notional)}</small>}
        </div>,
        <input aria-label={row.symbol + " " + t("单独涨跌幅 (%)", "Override (%)")} maxLength={6}
          value={draft.overrides[row.symbol] ?? ""} placeholder={draft.shock_pct}
          onChange={e => override(row.symbol, e.target.value)} />,
        <div>{amount(row.mark)} → {amount(row.projected)} <small>({delta(row.shock_pct)}%)</small></div>,
        <b className={tone(row.change)}>{delta(row.change)}</b>,
      ],
    }))} /> : <p className="empty">{t("当前没有持仓，现金与挂单冻结额保持不变。", "No open positions. Cash and order reserves stay fixed.")}</p>}
  </section>;
}

function Analysis({ wallet }: { wallet: Portfolio }) {
  const t = useT();
  const [draft, setDraft] = useState(initial);
  const [scenario, setScenario] = useState(initial);
  const query = useQuery({
    queryKey: ["exchange", "stress", wallet.user.id, wallet.reset_at, wallet.sequence, scenario],
    queryFn: async ({ signal }) => (await api.post<Report>("/exchange/stress", scenario, { signal })).data,
    retry: false, refetchOnWindowFocus: false, gcTime: 0,
  });
  const dirty = hashKey([draft]) !== hashKey([scenario]);
  const invalid = !valid(draft.shock_pct) || !Object.values(draft.overrides).every(valid);
  function apply(value: Scenario) {
    setDraft(value);
    if (hashKey([value]) === hashKey([scenario])) void query.refetch();
    else setScenario(value);
  }
  const submit = <button className="primary" type="submit" disabled={invalid || query.isFetching}>
    <IconRefresh size={16} />{t("重新试算", "Recalculate")}
  </button>;
  return <form className="wallet stress" onSubmit={e => { e.preventDefault(); if (!invalid) apply(draft); }}>
    <div className="page-top">
      <h1>{t("组合分析", "Portfolio analysis")}</h1>
      <Link to="/wallet" className="outline">{t("我的钱包", "My wallet")}<IconArrowRight size={15} /></Link>
    </div>
    <section className="panel stress-control">
      <h2>{t("压力测试", "Stress test")}</h2>
      <div className="stress-presets">
        {["-30", "-10", "0", "10", "30"].map(p => <button type="button" key={p}
          aria-pressed={p === draft.shock_pct && !Object.keys(draft.overrides).length}
          onClick={() => apply(preset(p))}>{delta(p)}%</button>)}
      </div>
      <label>{t("统一涨跌幅 (%)", "Common move (%)")}
        <input value={draft.shock_pct} maxLength={6} onChange={e => setDraft({ ...draft, shock_pct: e.target.value })} />
      </label>
      {submit}
      {invalid ? <p role="alert" className="down">{t("请输入 −99.99 到 99.99 的百分数，最多两位小数。", "Enter a percentage from −99.99 to 99.99 with up to two decimals.")}</p>
        : dirty && <p role="status" className="gold">{t("输入已更改，重新试算后更新结果。", "Inputs changed. Recalculate to update the results.")}</p>}
      <p>{t("仅按假设价格重估持仓。现金和挂单不变，不站内成交、强平退出、费用或资金费结算。",
        "Revalues positions only. Cash and orders stay fixed. No fills, liquidation exits, fees or funding are simulated.")}</p>
    </section>
    {query.isFetching && <p role="status">{t("试算中…", "Calculating…")}</p>}
    {query.isError ? <p role="alert" className="down">{localError(query.error, t)}</p> :
      query.data && <>
        <Impact data={query.data} />
        <MarginRisk data={query.data} />
        <PortfolioMargin data={query.data} />
        <ExposureTable rows={query.data.rows} draft={draft} setDraft={setDraft} />
        {query.data.rows.length > 0 && <div className="stress-end">
          <p>{t("标记价与情景价使用各品种的报价币种。金额均为练习 USDT。", "Marks and scenario prices use the instrument’s quote currency. Values are in practice USDT.")}</p>
          {submit}
        </div>}
      </>}
  </form>;
}

export default function Stress() {
  return <Protected>{wallet => <Analysis key={wallet.user.id + ":" + wallet.reset_at} wallet={wallet} />}</Protected>;
}
