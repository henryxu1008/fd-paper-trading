import { IconArrowUpRight, IconChartLine, IconWallet, IconReceipt, IconChevronDown, IconChartDonut, IconInfoCircle } from "@tabler/icons-react";
import { fundedCopies } from "./CopyPerformance";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { amount, fmt, signed, tone, utc } from "./format";
import { useT } from "./language";
import { AssetActions } from "./AssetActions";
import { EquityCurve } from "./EquityCurve";
import type { Portfolio } from "./types";

interface Point { time: number; equity: string; pnl: string }

export function AssetOverview({ wallet: w }: { wallet: Portfolio }) {
  const t = useT();
  const series = useQuery<Point[]>({
    queryKey: ["exchange", "portfolio", "performance", w.user.id, w.reset_at, Math.floor(w.time / 3600)],
    queryFn: async ({ signal }) => (await api.get<Point[]>("/exchange/performance", { signal })).data,
    enabled: w.pnl != null, staleTime: 300_000,
  });
  const curve = useMemo(() => {
    const data = Array.isArray(series.data) ? series.data : [];
    return { times: data.map(p => p.time), values: data.map(p => Number(p.pnl)) };
  }, [series.data]);
  const balances = [
    [w.risk?.cross_ratio != null ? t("交易账户", "Trading account") : t("交易可用", "Trading"), w.available, "#f0b90b"],
    [t("资金账户", "Funding"), w.funding_account ?? "0", "#76aaff"],
    [t("挂单冻结", "Reserved"), w.reserved, "#e58076"],
    [t("现货市值", "Spot"), w.spot, "#0ecb81"],
    [t("合约权益", "Perpetuals"), w.futures, "#ad92ef"],
    [t("期权内在价值", "Options"), w.options, "#ffa25c"],
    [t("策略与跟单权益", "Strategies & copies"), w.copy_value ?? "0", "#29c6de"],
    [t("其他货币", "Currencies"), w.converted ?? "0", "#d68ccc"],
  ];
  const pnl = w.pnl ?? "0";
  const total = balances.reduce((sum, [,v]) => sum + Math.max(0,Number(v)),0);
  let offset = 0;
  const stops = balances.filter(([,v])=>Number(v)>0).map(([,v,color])=>{
    const start = offset;
    offset += Number(v) / total * 100;
    return color + " " + start + "% " + offset + "%";
  });
  return <section className="asset-overview">
    <div className="wh-hero panel">
      <div className="wh-top">
        <div className="wh-equity">
          <p>{t("账户总权益", "Total equity")} · USDT <span>{t("模拟资金","Demo funds")}</span></p>
          <strong>{fmt(w.equity, 4)}</strong>
          {w.risk?.cross_ratio != null && <p>{t("可动用资金", "Spendable")} · {amount(w.risk.spendable)} USDT</p>}
          <p><IconInfoCircle size={15}/>{t("站内余额不可提现。", "Site balances cannot be withdrawn.")}</p>
        </div>
        <nav className="wh-quick">
          <Link className="primary" to="/funding"><IconWallet size={19}/>{t("资金中心", "Funding center")}</Link>
          <Link className="outline" to="/orders"><IconReceipt size={19}/>{t("订单中心", "Order center")}</Link>
        </nav>
      </div>
      <AssetActions key={w.user.id} wallet={w} />
    </div>
    <div className="wh-grid">
      <section className="panel wh-breakdown">
        <h2><IconChartDonut size={20}/>{t("资产分布","Asset allocation")}<small>USDT</small></h2>
        <div className="wh-distribution">
          <div className="wh-ring" aria-hidden="true" style={{background:total>0?"conic-gradient("+stops.join(",")+")":"var(--line)"}}>
            <span>₮</span>
            {balances.map(([label,value,color])=>Number(value)>0 &&
              <i key={label} style={{flexGrow:Number(value),background:color}}/>)}
          </div>
          <dl className="balance-grid">{balances.map(([label, value, color]) =>
          <div key={label}><dt><i style={{ background: color }} />{label}</dt><dd>{amount(value)}</dd></div>)}</dl>
        </div>
      </section>
      <section className="panel account-returns">
        <h2><IconChartLine size={20}/>{t("损益概览","Performance")}<Link to="/review">{t("交易复盘","Trade review")}<IconArrowUpRight size={15}/></Link></h2>
        <div className="return-metrics">
          <div><p>{t("累计净损益", "Net P&L")}</p><b className={tone(pnl)}>{signed(pnl, 4)}</b></div>
          <div><p>{t("资金账户净流入", "Net funding flows")}</p><b>{amount(w.net_flow ?? "0")}</b></div>
        </div>
        {curve.times.length > 1 ? <>
          <EquityCurve {...curve} start={0} interval={3600} />
          <small>{t("近 30 天损益采样", "30-day P&L samples")} · {utc(curve.times[0], true).slice(0, 10)} – {utc(curve.times[curve.times.length - 1], true).slice(0, 16)} UTC</small>
        </> : <p className="sample-note">{series.isError ? t("损益历史加载失败。", "P&L history unavailable.") :
          t("按小时记录实际查看过的权益。跨两个时段后显示近 30 天损益曲线。", "Hourly observations since reset. A 30-day P&L graph appears after two samples.")}</p>}
      </section>
    </div>
    {!!w.currencies?.length && <div className="currency-list">{w.currencies.map(row =>
      <span key={row.asset}><b>{row.asset}</b> {amount(row.amount)} <small>≈ {amount(row.value)} USDT</small></span>)}</div>}
    <details className="wh-tools panel">
      <summary>{t("交易与工具","Trading & tools")}<IconChevronDown size={18}/></summary>
      <div className="asset-links">
      <Link to="/accounting">{t("资金对账", "Reconciliation")}</Link>
      <Link to="/stress">{t("组合分析", "Portfolio analysis")}</Link>
      <Link to="/trade/BTCUSDT">{t("现货交易", "Spot")}</Link><Link to="/futures/BTCUSDT">{t("永续合约", "Perpetuals")}</Link>
      <Link to="/options/BTCUSDT">{t("期权交易", "Options")}</Link>
      <Link to="/strategies?tab=mine">{t("我的策略", "My strategies")} ({w.copies?.filter(p => p.origin === "strategy").length ?? 0})</Link>
      <Link to="/bots?tab=mine">{t("我的机器人", "My bots")} ({w.copies?.filter(p => p.origin === "bot").length ?? 0})</Link>
      <Link to="/copy-trading?tab=mine">{t("我的跟单", "Following")} ({fundedCopies(w.copies).length})</Link>
      </div>
    </details>
  </section>;
}
