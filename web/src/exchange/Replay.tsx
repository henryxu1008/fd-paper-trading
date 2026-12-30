import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconX } from "@tabler/icons-react";
import { api } from "../api/client";
import { ChartGroup, Pane } from "./ChartPane";
import { fmt, utc } from "./format";
import { useT } from "./language";
import { trialHomeText } from "./locales/trialHome";
import type { Detail, Market } from "./types";

type Sample = { time: number; price: string; bid: string; ask: string };
type Recording = { samples: Sample[]; source: string; book_kind?: Detail["book_kind"] };

export default function Replay({ market, close }: { market: Market; close: () => void }) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [index, setIndex] = useState<number>();
  const [playing, setPlaying] = useState(false);
  const group = useMemo(() => new ChartGroup(), []);
  const { data: recording, isError, isLoading } = useQuery({
    queryKey: ["exchange", "replay", market.symbol],
    queryFn: async ({ signal }) => (await api.get<Recording>("/exchange/replay", {
      params: { symbol: market.symbol }, signal,
    })).data,
    staleTime: Infinity, gcTime: 0, retry: false,
  });
  const data = recording?.samples ?? [];
  const last = data.length - 1;
  const current = Math.min(last, index ?? Math.floor(data.length / 2));
  const sample = data[current];
  const candles = useMemo(() => data.slice(0, current + 1).map(({ price, time }) => ({
    time, open: price, high: price, low: price, close: price, volume: null,
  })), [current, data]);
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    if (!playing) return;
    if (current >= last) { setPlaying(false); return; }
    const timer = window.setTimeout(() => setIndex(current + 1), 200);
    return () => window.clearTimeout(timer);
  }, [playing, current, last]);
  const title = t("行情回放", "Replay");
  return <dialog className="help-dialog replay" ref={dialog} aria-label={title} onClose={close}>
    <div>
      <button className="dialog-close icon-button" aria-label={t("关闭", "Dismiss")} onClick={() => dialog.current?.close()}><IconX size={18} /></button>
      <h2>{market.symbol} · {title}</h2>
      {recording?.book_kind === "simulated" && <p className="gold">{trialHomeText(t)("reference")}</p>}
      {recording?.source === "hyperliquid_xyz" && <p className="gold">{trialHomeText(t)("contract")}</p>}
      <p>{t("最近的有效报价，仅供回看。当前持仓和委托仍按实时行情处理。",
        "Recent executable samples for review. Open positions and orders continue on the current feed.")}</p>
      {isLoading ? <p>{t("读取中…", "Loading…")}</p> : !sample ? <p>{isError ?
        t("读取失败，请稍后重试。", "Could not load samples.") : t("近期暂无有效报价。", "No recent samples.")}</p> : <>
        <time>{utc(sample.time, true)} UTC</time>
        <strong>{fmt(sample.price, market.precision)} {market.quote}</strong>
        <Pane mode="area" precision={market.precision} candles={candles} lines={[]} group={group} />
        <div className="form-row">
          <span className="up">{t("买一", "Bid")} {fmt(sample.bid, market.precision)}</span>
          <span className="down">{t("卖一", "Ask")} {fmt(sample.ask, market.precision)}</span>
        </div>
        <div className="form-row">
          <button className="outline" disabled={last < 1} onClick={() => {
            if (current === last) setIndex(0);
            setPlaying(!playing);
          }}>{playing ? t("暂停", "Pause") : t("播放", "Play")}</button>
          <input aria-label={t("回放进度", "Playback position")} type="range" min="0" max={last} value={current}
            onChange={event => { setIndex(event.target.valueAsNumber); setPlaying(false); }} />
          <output>{current + 1} / {data.length}</output>
        </div>
      </>}
    </div>
  </dialog>;
}
