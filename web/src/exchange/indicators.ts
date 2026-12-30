import { adx, atr, bollingerbands, ema, macd, rsi, sma, stochastic, vwap } from "technicalindicators";
import type { Candle } from "./types";

export const overlays = ["MA", "EMA", "BOLL", "VWAP"] as const;
export const oscillators = ["MACD", "KDJ", "RSI", "ATR", "ADX"] as const;
export const studies = [...overlays, ...oscillators] as const;
export type Study = typeof studies[number];
export type StudyLine = {
  label: string;
  color: string;
  values: (number | undefined)[];
  bars?: boolean;
};
export const gold = "#f0b90b", cyan = "#25b9d6", violet = "#c585ff", pink = "#ff62bc";
const line = (label: string, color: string, values: StudyLine["values"]): StudyLine => ({ label, color, values });

/** Libraries drop the warm-up periods. All series are right-aligned with the candle timestamps. */
export function calculate(study: Study, candles: Candle[]): StudyLine[] {
  const values = candles.map(bar => Number(bar.close));
  const prices = () => ({ high: candles.map(b => Number(b.high)), low: candles.map(b => Number(b.low)), close: values });
  switch (study) {
    case "MA":
      return [5, 10, 20, 30].map((period, i) =>
        line("MA" + period, [gold, pink, cyan, "#fa8c32"][i], sma({ period, values })));
    case "EMA":
      return [12, 26].map((period, i) => line("EMA" + period, i ? "#fe8fa0" : "#a3de80", ema({ period, values })));
    case "VWAP": {
      const volume = candles.flatMap(b => b.volume == null ? [] : [b.volume]);
      if (volume.length !== candles.length) return [];
      // Anchor to the first candle in the requested history, not the current viewport.
      return [line("VWAP", "#849dff", vwap({ ...prices(), volume })
        .map(price => Number.isFinite(price) ? price : undefined))];
    }
    case "ATR":
      return [line("ATR14", cyan, atr({ ...prices(), period: 14 }))];
    case "ADX": {
      const data = adx({ ...prices(), period: 14 });
      return [line("ADX", gold, data.map(r => r.adx)), line("+DI", "#0ecb81", data.map(r => r.pdi)),
        line("−DI", "#f6465d", data.map(r => r.mdi))];
    }
    case "BOLL": {
      const bands = bollingerbands({ values, period: 20, stdDev: 2 });
      return [
        line("UP", violet, bands.map(b => b.upper)), line("MB", gold, bands.map(b => b.middle)),
        line("DN", cyan, bands.map(b => b.lower)),
      ];
    }
    case "MACD": {
      const result = macd({ values, fastPeriod: 12, slowPeriod: 26, signalPeriod: 9,
        SimpleMAOscillator: false, SimpleMASignal: false });
      return [
        { ...line("MACD", "#d8dfe7", result.map(b => b.histogram == null ? undefined : 2 * b.histogram)), bars: true },
        line("DIF", gold, result.map(b => b.MACD)), line("DEA", violet, result.map(b => b.signal)),
      ];
    }
    case "KDJ": {
      const raw = stochastic({ ...prices(), period: 9, signalPeriod: 3 });
      // Chinese KDJ uses two successive 1/3 smoothings of the stochastic value, seeded at 50.
      let k = 50, d = 50;
      const data = raw.map(({ k: rsv }) => {
        k = (2 * k + rsv) / 3;
        d = (2 * d + k) / 3;
        return { k, d, j: 3 * k - 2 * d };
      });
      return [line("K", gold, data.map(r => r.k)), line("D", violet, data.map(r => r.d)),
        line("J", cyan, data.map(r => r.j))];
    }
    case "RSI":
      return [14, 6].map((period, i) => line("RSI" + period, i ? violet : gold, rsi({ values, period })));
  }
}

export function atPoint(series: StudyLine, index: number, length: number) {
  return series.values[index + series.values.length - length];
}
