import { expect, it } from "vitest";
import { btc, rules } from "./fixtures.testdata";
import { estimate } from "./estimate";
import { optionOutcomes } from "./OptionPayoff";

it.each([true, false])("uses the actual premium and the first profitable tick of a CALL or PUT (%s)", call => {
  const ticket = { product: "options" as const, positive: call, leverage: 1, rules,
    market: { ...btc, quote_per_usdt: "150" }, duration: 300, offset: 20 };
  const size = estimate(ticket, "").sizeFor("1.9999", 100);
  const { strike, premium, filled } = estimate(ticket, size);
  const result = optionOutcomes({ call, strike, premium, quantity: filled, market: ticket.market })!;
  const threshold = result.threshold!;
  expect(premium.lte("1.9999")).toBe(true);
  expect(result.net(threshold).gte(0)).toBe(true);
  expect(result.net(threshold.plus(call ? "-0.01" : "0.01")).lt(0)).toBe(true);
  expect(result.net(strike).eq(premium.neg())).toBe(true);
});

it("respects the tick floor even when a put has no reachable positive break-even", () => {
  const market = { ...btc, price: "0.02" };
  const { strike, premium, filled } = estimate({ market, positive: false, product: "options",
    rules, offset: 1, leverage: 1, duration: 60 }, "50");
  expect(premium.toFixed()).toBe("0.5");
  expect(optionOutcomes({ market, call: false, strike, premium, quantity: filled })?.threshold).toBeUndefined();
});
