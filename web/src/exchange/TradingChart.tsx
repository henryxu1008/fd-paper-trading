import { useLayoutEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChartGroup, Pane } from "./ChartPane";
import { IconMaximize, IconMinimize, IconRestore } from "@tabler/icons-react";
import { useT } from "./language";
import { useExchange } from "./data";
import { intervals, type Detail, type Interval, type Market, type Product } from "./types";
import { calculate, oscillators, overlays, studies, type Study, type StudyLine } from "./indicators";
import Replay from "./Replay";
import { DrawingPane } from "./DrawingPane";
import { drawingPrefix } from "./ownerStorage";
import { orderLines } from "./chartOrders";
import type { PickChart } from "./ticketDraft";

type ChartProps = {
  detail: Detail; market: Market; option?: boolean; product?: Product; draftRevision?: number;
  choose?: PickChart; group?: ChartGroup; compact?: boolean; onInterval?: (tf: Interval) => void; paper?: boolean;
};

export default function TradingChart({ detail, market, option = false, group: shared, compact, choose, product,
  onInterval, paper, draftRevision }: ChartProps) {
  const t = useT();
  const { portfolio, signedIn, walletFailed } = useExchange();
  const [params, setParams] = useSearchParams();
  const [area, setArea] = useState(option);
  const [expanded, setExpanded] = useState(false);
  const [replay, setReplay] = useState(false);
  const [enabled, setEnabled] = useState<Study[]>(option ? [] : ["MA", "MACD", "KDJ"]);
  const [showOrders, setShowOrders] = useState(true);
  const canAnnotate = signedIn && paper && !compact && product;
  const annotations = useMemo(() => canAnnotate && showOrders && !walletFailed
    ? orderLines(portfolio, canAnnotate, market, t) : undefined,
  [canAnnotate, showOrders, walletFailed, portfolio, market, t]);
  const group = useMemo(() => shared ?? new ChartGroup(), [detail.timeframe, detail.symbol, shared]);
  const data = useMemo(() => {
    const lines = new Map<Study, StudyLine[]>();
    if (!compact) for (const id of enabled) lines.set(id, calculate(id, detail.candles));
    return lines;
  }, [detail.candles, enabled, compact]);
  const lines = useMemo(() => overlays.flatMap(id => data.get(id) ?? []), [data]);
  useLayoutEffect(() => {
    if (!expanded || replay) return;
    const escape = (evt: KeyboardEvent) => {
      if (evt.key === "Escape" && !evt.defaultPrevented && !document.querySelector("dialog[open]")) setExpanded(false);
    };
    document.addEventListener("keydown", escape);
    document.body.classList.add("chart-open");
    return () => {
      document.removeEventListener("keydown", escape);
      document.body.classList.remove("chart-open");
    };
  }, [expanded, replay]);
  const common = { candles: detail.candles, precision: market.precision, group };
  if (compact) return <div className="charts compact">
    <Pane mode={area ? "area" : "candles"} lines={lines} {...common} />
  </div>;
  const owner = signedIn ? portfolio?.user.id : "guest";
  const scope = drawingPrefix(owner ?? "") + [product, detail.symbol, detail.timeframe].join(":");
  const active = paper && product === "futures" && signedIn && !walletFailed ? portfolio?.active.filter(p =>
    p.product === product && p.symbol === market.symbol && p.status === "ACTIVE" && !p.plan?.exit) ?? [] : [];
  return <div className={"charts" + (expanded ? " expanded" : "")}>
    <div className="chart-tools">
      {expanded && <strong>{market.base}/{market.quote}</strong>}
      <div>{intervals.map(tf => <button key={tf} aria-pressed={detail.timeframe === tf}
        onClick={() => {
          if (onInterval) return onInterval(tf);
          const next = new URLSearchParams(params);
          next.set("tf", tf);
          setParams(next, { replace: true });
        }}>{tf}</button>)}</div>
      <div>
        <button aria-pressed={!area} onClick={() => setArea(false)}>{t("K线", "Candles")}</button>
        <button aria-pressed={area} onClick={() => setArea(true)}>{t("分时", "Line")}</button>
        <button onClick={() => setReplay(true)}>{t("行情回放", "Replay")}</button>
        {canAnnotate && <button aria-pressed={showOrders} onClick={() => setShowOrders(value => !value)}>
          {t("委托与持仓线", "Order & position lines")}
        </button>}
        <button className="icon-button reset-chart" title={t("还原缩放", "Reset zoom")} aria-label={t("还原缩放", "Reset zoom")}
          onClick={() => group.reset()}><IconRestore size={16} /></button>
        <button className="icon-button" aria-label={expanded ? t("退出全屏", "Exit full screen") : t("全屏", "Full screen")}
          onClick={() => setExpanded(!expanded)}>{expanded ? <IconMinimize size={16} /> : <IconMaximize size={16} />}</button>
      </div>
    </div>
    {replay && <Replay market={market} close={() => setReplay(false)} />}
    {owner ? <DrawingPane key={scope + (paper ? ":paper" : ":view")} scope={scope} detail={detail} market={market} positions={active}
      mode={area ? "area" : "candles"} lines={lines} group={group} draftRevision={draftRevision} annotations={annotations}
      choose={paper && signedIn && choose && !option ? (price, mode) => {
        setExpanded(false);
        choose(price, mode);
      } : undefined} />
      : <Pane mode={area ? "area" : "candles"} lines={lines} {...common} />}
    <div className="indicator-tools">
      <span>{t("技术指标", "Indicators")}</span>
      {studies.map(id => <button key={id} disabled={id === "VWAP" && detail.candles.some(bar => bar.volume == null)}
        aria-pressed={enabled.includes(id)}
        onClick={() => setEnabled(prev => prev.includes(id) ? prev.filter(n => n !== id) : [...prev, id])}>
        {id === "MA" ? t("均线 ", "") : id === "BOLL" ? t("布林带 ", "") : ""}{id}
      </button>)}
    </div>
    {oscillators.map(id => {
      const lines = data.get(id);
      return lines && <Pane key={id} mode={id} lines={lines} {...common} />;
    })}
  </div>;
}
