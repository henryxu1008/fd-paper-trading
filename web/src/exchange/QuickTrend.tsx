import { useMemo } from "react";
import { ChartGroup, Pane } from "./ChartPane";
import type { Candle } from "./types";

// Share the terminal's chart without fetching its renderer on a collapsed phone ticket.
export default function QuickTrend({ candles, precision }: { candles: Candle[]; precision: number }) {
  const group = useMemo(() => new ChartGroup(), []);
  return <Pane mode="area" candles={candles} precision={precision} group={group} lines={[]} />;
}
