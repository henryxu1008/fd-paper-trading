import { describe, expect, it } from "vitest";
import Decimal from "decimal.js";
import { estimate, validAmount, type Ticket } from "./estimate";
import { btc, rules } from "./fixtures.testdata";
import { findMarkets, utc } from "./format";
import { atPoint, calculate, studies } from "./indicators";

const ticket: Ticket = { market: btc, product: "spot", positive: true, rules, leverage: 5, duration: 300, offset: 10 };
const preview = (options: Partial<Ticket>, qty = "0.01") => estimate({ ...ticket, ...options }, qty);

describe("decimal order sizing", () => {
  it("reserves a protective sell even when part could clear the current book", () => {
    const options = { positive: false, levels: [{ price: "99.99", quantity: 1, total: 1 }] };
    const reservation = preview({ ...options, protectiveSell: true }, "2");
    expect(reservation.filled.isZero() && reservation.cash.isZero() && reservation.fee.isZero()).toBe(true);
    expect(reservation.left.toNumber()).toBe(2);
    expect(reservation.sizeFor("2", 100)).toBe("2");
    expect(preview(options, "2").cash.toFixed()).toBe("99.89001");
  });

  it("admits the entire requested futures market size before a partial IOC fill", () => {
    const calc = preview({ product: "futures", levels: [{ price: btc.ask, quantity: .1, total: .1 }] }, "1");
    expect(calc.notional.toFixed()).toBe("5000.125");
    expect(calc.riskNotional.toFixed()).toBe("50001.25");
  });
  it("sweeps the ladder, respects limit prices and distinguishes resting size from IOC", () => {
    const levels = [
      { price: "50001.25", quantity: 0.004, total: 0.004 },
      { price: "50002.25", quantity: 0.006, total: 0.01 },
    ];
    const market = preview({ levels }, "0.02");
    expect(market.price.toFixed()).toBe("50001.85");
    expect(market.notional.toFixed()).toBe("500.0185");
    expect(market.left.toFixed()).toBe("0.01");
    expect(market.pending).toBe(false);
    const limit = preview({ levels, limit: "50001.25" });
    expect(limit.left.toFixed()).toBe("0.006");
    expect(limit.pending).toBe(true);
    expect(limit.notional.toFixed()).toBe("500.0125");
    const stop = preview({ levels, stop: "51000", product: "futures" });
    expect(stop.filled.isZero()).toBe(true);
    expect(stop.cash.toFixed()).toBe("102.204");
    expect(stop.sizeFor("102", 100, true)).toBe("0.01");
  });
  it("rejects noncanonical numbers and excess precision", () => {
    for (const input of ["01", "0.0", "0", "", "1e3", " NaN", "-3", ".1", "0.0000001", "1000000000", "2."])
      expect(validAmount(input)).toBe(false);
    expect(validAmount("3.001", 2)).toBe(false);
    expect(validAmount("3.010", 2)).toBe(true);
    expect(validAmount("0.000001")).toBe(true);
    expect(validAmount("999999999.999999")).toBe(true);
  });
  it("cancels the residual for IOC and prices a rejected FOK at zero exposure", () => {
    const levels = [
      { price: btc.ask, quantity: 0.004, total: 0.004 },
      { price: "50010", quantity: 0.006, total: 0.01 },
    ];
    const ioc = preview({ limit: btc.ask, levels, execution: { time_in_force: "IOC" } });
    expect(ioc.pending).toBe(false);
    expect(ioc.notional.toFixed()).toBe("200.005");
    expect(ioc.cash.toFixed()).toBe("200.205005");
    expect(ioc.left.toFixed()).toBe("0.006");
    expect(ioc.depthLimit).toBe(0.004);
    expect(ioc.orderValue.toFixed()).toBe("500.0125");
    expect(ioc.sizeFor("1000", 100)).toBe("0.004");
    const fok = preview({ limit: btc.ask, levels, execution: { time_in_force: "FOK" } });
    expect(fok.pending).toBe(false);
    expect(fok.filled.isZero() && fok.cash.isZero() && fok.fee.isZero()).toBe(true);
    expect(fok.left.toFixed()).toBe("0.01");
    const full = preview({ levels, execution: { time_in_force: "FOK" } });
    expect(full.filled.toFixed()).toBe("0.01");
    const post = preview({ limit: btc.ask, levels, execution: { time_in_force: "GTC", post_only: true } });
    expect(post.rejected).toBe(true);
    expect(post.pending).toBe(false);
    expect(post.filled.isZero() && post.fee.isZero() && post.cash.isZero()).toBe(true);
    const empty = preview({ levels: [], execution: { time_in_force: "FOK" } });
    expect(empty.rejected && empty.filled.isZero()).toBe(true);
  });
  it("crosses only the released slice and reserves every remaining lot at the limit", () => {
    const levels = [{ price: btc.ask, quantity: 1, total: 1 }];
    const ice = preview({ limit: "60000", levels, execution: { display_quantity: "0.003" } });
    expect(ice.filled.toFixed()).toBe("0.003");
    expect(ice.left.toFixed()).toBe("0.007");
    expect(ice.cash.toFixed()).toBe("570.57375375");
    const twap = preview({ limit: "60000", levels, execution: { twap_slices: 3 } });
    expect(twap.visible.toFixed()).toBe("0.003333");
    expect(twap.left.toFixed()).toBe("0.006667");
    expect(twap.pending).toBe(true);
    for (const policy of [{ display_quantity: "0.003" }, { twap_slices: 3 }]) {
      const spec = { limit: "60000", levels, execution: policy };
      const q = preview(spec).sizeFor("200", 100);
      expect(preview(spec, q).cash.lte("200")).toBe(true);
      expect(preview(spec, new Decimal(q).plus(rules.quantity_step).toFixed()).cash.gt("200")).toBe(true);
    }
  });
  it("separates the executable price and pending reserve", () => {
    expect(preview({}).notional.toFixed()).toBe("500.0125");
    expect(preview({}).cash.toFixed()).toBe("500.5125125");
    expect(preview({ positive: false }).cash.toFixed()).toBe("499.4875125");
    expect(preview({ limit: "20000" }).cash.toFixed()).toBe("200.2");
    expect(preview({ limit: "" }).sizeFor("10000", 25)).toBe("");
    expect(preview({ positive: false }).sizeFor("0.003333", 50)).toBe("0.001666");
  });
  it("prices crossing limits at the best offer or bid and reserves resting limits at the requested price", () => {
    for (const positive of [true, false]) {
      const market = preview({ positive });
      const limit = preview({ positive, limit: positive ? "1000000" : "10" });
      expect(limit.crossing).toBe(true);
      expect(limit.notional.eq(market.notional)).toBe(true);
      expect(limit.cash.eq(market.cash)).toBe(true);
      expect(limit.fee.eq(market.fee)).toBe(true);
      expect(limit.sizeFor("10000", 100)).toBe(market.sizeFor("10000", 100));
      expect(preview({ positive, limit: positive ? btc.ask : btc.bid }).crossing).toBe(true);
      const resting = preview({ positive, limit: "50000" });
      expect(resting.crossing).toBe(false);
      expect(resting.notional.toFixed()).toBe("500");
      expect(preview({ positive, limit: "" }).notional.isZero()).toBe(true);
    }
  });
  it("previews isolated collateral, fees, option tick offsets and premiums", () => {
    const perp = preview({ product: "futures", positive: false, leverage: 10 });
    expect(perp.margin.toFixed()).toBe("49.99875");
    expect(perp.fee.toFixed()).toBe("0.199995");
    const option = preview({ product: "options", positive: false, duration: 60 });
    expect(option.strike.toFixed()).toBe("49999.9");
    expect(option.cash.toFixed()).toBe("0.25");
    const cheap = preview({ product: "options", market: { ...btc, price: "1" }, duration: 60 });
    expect(cheap.cash.toFixed()).toBe("0.0001");
  });
  it.each(["spot", "futures", "options"] as const)("bounds %s sizes by available funds after rounding", product => {
    for (const [price, fx] of [["0.04815", "1"], ["161.78", "150"], ["49000.45", "1"]]) {
      for (const leverage of [1, 3, 75, 100]) {
        const market = { ...btc, ask: price, bid: price, price, quote_per_usdt: fx, precision: 5 };
        const spec = { market, product, leverage };
        const budget = "280.86419917";
        for (const percent of [25, 50, 75, 100]) {
          const quantity = preview(spec).sizeFor(budget, percent);
          expect(validAmount(quantity)).toBe(true);
          const limit = new Decimal(budget).times(percent).div(100);
          expect(preview(spec, quantity).cash.lte(limit)).toBe(true);
          const next = new Decimal(quantity).plus(rules.quantity_step).toFixed();
          expect(preview(spec, next).cash.gt(limit)).toBe(true);
        }
      }
    }
  });
});

describe("chart data and search", () => {
  const candles = Array.from({ length: 100 }, (_, n) => ({
    open: String(99 + n), close: String(100 + n), high: String(101 + n), low: String(98 + n),
    time: 100000 + 60 * n, volume: 3,
  }));
  it("aligns indicator warm-up with the correct candle", () => {
    const [ma] = calculate("MA", candles);
    expect(atPoint(ma, 3, 100)).toBeUndefined();
    expect(atPoint(ma, 4, 100)).toBe(102);
    expect(atPoint(ma, 99, 100)).toBe(197);
    const [, middle] = calculate("BOLL", candles);
    expect(atPoint(middle, 99, 100)).toBe(189.5);
    const [k,d,j] = calculate("KDJ", candles);
    expect(j.values[0]).toBeCloseTo(3 * k.values[0]! - 2 * d.values[0]!);
    expect(calculate("RSI", candles)[0].values[0]).toBe(100);
    for (const id of studies) {
      for (const s of calculate(id, candles)) {
        expect(s.values.length).toBeLessThanOrEqual(candles.length);
        expect(s.values.every(v => v === undefined || Number.isFinite(v))).toBe(true);
      }
    }
  });
  it("searches symbols with separators and translated names", () => {
    for (const term of ["btc/usdt", "BTC-USDT", "btc usdt ", "bitcoin", "比特币"])
      expect(findMarkets([btc], term)).toEqual([btc]);
    expect(findMarkets([btc], "AAPL")).toEqual([]);
    expect(utc(0, true)).toBe("1970-01-01 00:00:00");
  });
});
