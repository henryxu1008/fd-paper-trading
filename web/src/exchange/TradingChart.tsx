import { useLayoutEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChartGroup, Pane } from "./ChartPane";
import { IconMaximize, IconMinimize, IconRestore } from "@tabler/icons-react";
import { useT } from "./language";
import { intervals, type Detail, type Market } from "./types";
import { calculate, studies, type Study, type StudyLine } from "./indicators";
import Replay from "./Replay";

export default function TradingChart({ detail, market, option = false }: { detail: Detail; market: Market; option?: boolean }) {
  const t = useT();
  const [params, setParams] = useSearchParams();
  const [area, setArea] = useState(option);
  const [expanded, setExpanded] = useState(false);
  const [replay, setReplay] = useState(false);
  const [enabled, setEnabled] = useState<Study[]>(option ? [] : ["MA", "MACD", "KDJ"]);
  const group = useMemo(() => new ChartGroup(), [detail.timeframe, detail.symbol]);
  const data = useMemo(() => {
    const lines = new Map<Study, StudyLine[]>();
    for (const id of enabled) lines.set(id, calculate(id, detail.candles));
    return lines;
  }, [detail.candles, enabled]);
  const overlays = useMemo(() => [...(data.get("MA") ?? []), ...(data.get("BOLL") ?? [])], [data]);
  useLayoutEffect(() => {
    if (!expanded || replay) return;
    const escape = (evt: KeyboardEvent) => { if (evt.key === "Escape") setExpanded(false); };
    document.addEventListener("keydown", escape);
    document.body.classList.add("chart-open");
    return () => {
      document.removeEventListener("keydown", escape);
      document.body.classList.remove("chart-open");
    };
  }, [expanded, replay]);
  const common = { candles: detail.candles, precision: market.precision, group };
  return <div className={"charts" + (expanded ? " expanded" : "")}>
    <div className="chart-tools">
      {expanded && <strong>{market.base}/{market.quote}</strong>}
      <div>{intervals.map(tf => <button key={tf} aria-pressed={detail.timeframe === tf}
        onClick={() => { const next = new URLSearchParams(params); next.set("tf", tf); setParams(next, { replace: true }); }}>{tf}</button>)}</div>
      <div>
        <button aria-pressed={!area} onClick={() => setArea(false)}>{t("K线", "Candles")}</button>
        <button aria-pressed={area} onClick={() => setArea(true)}>{t("分时", "Line")}</button>
        <button onClick={() => setReplay(true)}>{t("行情回放", "Replay")}</button>
        <button className="icon-button reset-chart" title={t("还原缩放", "Reset zoom")} aria-label={t("还原缩放", "Reset zoom")}
          onClick={() => group.reset()}><IconRestore size={16} /></button>
        <button className="icon-button" aria-label={expanded ? t("退出全屏", "Exit full screen") : t("全屏", "Full screen")}
          onClick={() => setExpanded(!expanded)}>{expanded ? <IconMinimize size={16} /> : <IconMaximize size={16} />}</button>
      </div>
    </div>
    {replay && <Replay market={market} close={() => setReplay(false)} />}
    <Pane mode={area ? "area" : "candles"} lines={overlays} {...common} />
    <div className="indicator-tools">
      <span>{t("技术指标", "Indicators")}</span>
      {studies.map(id => <button key={id} aria-pressed={enabled.includes(id)}
        onClick={() => setEnabled(prev => prev.includes(id) ? prev.filter(n => n !== id) : [...prev, id])}>
        {id === "MA" ? t("均线 ", "") : id === "BOLL" ? t("布林带 ", "") : ""}{id}
      </button>)}
    </div>
    {(["MACD", "KDJ", "RSI"] as const).map(id => {
      const lines = data.get(id);
      return lines && <Pane key={id} mode={id} lines={lines} {...common} />;
    })}
  </div>;
}
