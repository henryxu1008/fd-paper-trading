import { useCallback, useState } from "react";

export type ChartMode = "limit" | "stop";
export type PickChart = (price: string, mode: ChartMode) => void;
export type ChartDraft = { mode: ChartMode; price: string };

// Keep order prices in memory only. Each chart pick starts a clean ticket,
// including when the user picks the very same price for a second time.
export function useTicketDraft() {
  const [limit, setLimit] = useState<string>();
  const [chartDraft, setChartDraft] = useState<ChartDraft>();
  const [revision, advance] = useState(0);
  const [chartRevision, resetChart] = useState(0);
  const resetDraft = useCallback(() => {
    setLimit(undefined);
    setChartDraft(undefined);
    advance(n => n + 1);
    resetChart(n => n + 1);
  }, []);
  const pickChart: PickChart = (price, mode) => {
    setLimit(mode === "limit" ? price : undefined);
    setChartDraft({ mode, price });
    advance(n => n + 1);
  };
  return { limit, setLimit, chartDraft, pickChart, resetDraft, revision, chartRevision };
}

export function shortcutBlocked(event: KeyboardEvent) {
  return event.defaultPrevented || event.repeat || event.isComposing || document.hidden
    || !!document.querySelector("dialog[open],.charts.expanded,.sketch-tools [aria-pressed=true]");
}
