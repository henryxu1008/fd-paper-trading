import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconArrowLeft, IconRefresh, IconTimeline } from "@tabler/icons-react";
import { api } from "../api/client";
import { pairName, utc } from "./format";
import { coverage, provider, type Gap, type RecordingReport } from "./historyData";
import { localError, useT } from "./language";
import type { Market, Snapshot } from "./types";

// Both endpoints use [start, stop). A gap crossing midnight needs both dates.
function windowLabel(start: number, stop: number, daily = false) {
  const first = utc(start, true), last = utc(stop, true);
  if (daily) return `[${first.slice(0, 10)}, ${last.slice(0, 10)})`;
  return `[${first}, ${first.slice(0, 10) === last.slice(0, 10) ? utc(stop) : last})`;
}

export function GapDetails({ gaps, daily, archive }: { gaps: Gap[]; daily?: boolean; archive?: boolean }) {
  const t = useT();
  if (!gaps.length) return null;
  return <details className="archive-gaps">
    <summary>{archive && t("有缺口，无法用于回测。", "Incomplete history cannot be backtested. ")}
      {t("缺失区间", "Gaps")} ({gaps.length})</summary>
    <p>{t("不含结束时间", "End excluded")} · {daily ? t("交易日期", "Session date") : "UTC"}<br />
      {gaps.map(g => windowLabel(g.start, g.stop, daily) + " × " + g.count).join("\n")}</p>
  </details>;
}

function RecordingStats({ report }: { report: RecordingReport }) {
  const t = useT();
  const { mode, source, reference, observed, usable, expected, closed, unverified_depth, missing } = report;
  const synthetic = mode === "synthetic";
  if (mode === "unavailable") return <p>{t("此品种暂无可用的录制源。", "No recording source for this market.")}</p>;
  return <>
    <p>{provider(source, t)} {reference} · {windowLabel(report.start, report.stop)} UTC · {report.step} s</p>
    <div className="recording-stats">
      <span>{synthetic ? t("可重现率", "Reproducible") : t("录制覆盖率", "Recorded coverage")}
        <b className={!expected ? "" : missing ? "down" : "up"}>{coverage(synthetic ? usable : observed, expected)}</b></span>
      {!synthetic && <span>{t("已录制 / 应录制", "Recorded / expected")}<b>{observed} / {expected}</b></span>}
      <span>{synthetic ? t("可重现 / 应有", "Reproducible / expected") : t("有效 / 应录制", "Usable / expected")}
        <b className={usable < expected ? "down" : ""}>{usable} / {expected}</b></span>
      <span>{t("缺失", "Missing")}<b className={missing ? "down" : ""}>{missing}</b></span>
      <span>{t("休市", "Closed")}<b>{closed}</b></span>
      {source === "binance_spot" && <>
        <span>{t("盘口时间已核实", "Depth time verified")}<b>{usable - unverified_depth}</b></span>
        <span>{t("盘口时间未核实", "Depth time unverified")}<b className={unverified_depth ? "down" : ""}>{unverified_depth}</b></span>
      </>}
    </div>
    <p>{synthetic
      ? t("按本机规则重现合成行情，不计为实际录制。", "Synthetic quotes are reproducible and do not count as recordings.")
      : t("按完整采样周期统计，休市除外。缺失表示服务端未保留样本，不能据此判定断流。",
        "Counts cover completed intervals during trading hours. Missing server samples do not prove an outage.")}
      {source === "binance_spot" && " " + t("仅对有效样本核验盘口时间。", "Depth times are checked for usable samples only.")}</p>
    <GapDetails gaps={report.gaps} />
  </>;
}

export function RecordingQuality({ market, source, owner }: { market: Market; source: Snapshot["source"]; owner: string }) {
  const t = useT();
  const [minutes, setMinutes] = useState(15);
  const [until, setUntil] = useState<number>();
  const { symbol } = market;
  const query = useQuery({
    queryKey: ["exchange", "recording-quality", owner, source, symbol, minutes, until],
    queryFn: async ({ signal }) => (await api.get<RecordingReport>("/exchange/recording-quality", {
      params: { symbol, minutes, until }, signal,
    })).data,
    staleTime: Infinity, gcTime: 0, retry: false,
  });
  return <section className="panel recording-quality" aria-busy={query.isFetching}>
    <div className="data-heading">
      <h2><IconTimeline size={20} />{t("录制质量", "Recording quality")} · {pairName(market)}</h2>
      <div className="recording-controls">
        <select aria-label={t("统计时长", "Window length")} value={minutes} onChange={e => {
          setMinutes(Number(e.target.value)); setUntil(undefined);
        }}>
          {[1, 5, 15].map(n => <option value={n} key={n}>{n} {t("分钟", "min")}</option>)}
        </select>
        <button className="outline" disabled={query.isFetching || !query.data || query.data.mode === "unavailable"
          || query.data.start < Date.UTC(2000, 0, 1) / 1000}
          onClick={() => setUntil(query.data?.start)}><IconArrowLeft size={15} />{t("上一段", "Previous")}</button>
        <button className="outline" disabled={query.isFetching}
          onClick={() => until ? setUntil(undefined) : void query.refetch()}>
          <IconRefresh size={15} />{until ? t("回到最新", "Latest") : t("刷新", "Refresh")}</button>
      </div>
    </div>
    {query.isError ? <p role="alert" className="down">{localError(query.error, t)}</p>
      : query.data ? <RecordingStats report={query.data} /> : <p>{t("读取中…", "Loading…")}</p>}
  </section>;
}
