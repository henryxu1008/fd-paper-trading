import Decimal from "decimal.js";
import { useState } from "react";
import { amount, fmt, tone, utc } from "./format";
import { useT } from "./language";
import type { Market } from "./types";

// All payouts use the debited premium, including the one-tick minimum and
// the eight-decimal USDT rounding from estimate(). Never recompute a tariff.
type Terms = { market: Market; call: boolean; strike: Decimal; quantity: Decimal; premium: Decimal };
export function optionOutcomes({ market, call, strike, quantity, premium }: Terms) {
  if (!quantity.gt(0)) return;
  const direction = call ? 1 : -1;
  const cost = premium.times(market.quote_per_usdt).div(quantity);
  const threshold = strike.plus(cost.times(direction)).toDecimalPlaces(market.precision,
    call ? Decimal.ROUND_CEIL : Decimal.ROUND_FLOOR);
  function net(price: Decimal) {
    const spread = price.minus(strike).times(direction);
    const payout = spread.gt(0) ? spread.times(quantity).div(market.quote_per_usdt)
      .toDecimalPlaces(8, Decimal.ROUND_FLOOR) : premium.times(0);
    return payout.minus(premium);
  }
  return { threshold: threshold.gt(0) ? threshold : undefined, net };
}

export function OptionPayoff(props: Terms & { expires: number; budget?: string }) {
  const { market, quantity, premium, expires, budget } = props;
  const t = useT();
  const [price, setPrice] = useState("");
  const result = optionOutcomes(props);
  const sample = /^(0|[1-9]\d{0,10})(\.\d{1,12})?$/.test(price) ? new Decimal(price) : undefined;
  const pnl = sample?.gt(0) && sample.decimalPlaces() <= market.precision ? result?.net(sample) : undefined;
  return <section className="option-outcomes">
    <div className="form-row"><span>{t("预计到期 (UTC)", "Est. expiry (UTC)")}</span><b>{utc(expires, true)}</b></div>
    {result && <>
      {budget && <div className="form-row"><span>{t("未使用预算", "Unused budget")}</span>
        <b>{amount(premium.neg().plus(budget).toFixed())} USDT</b></div>}
      <div className="form-row"><span>{t("最大亏损", "Max loss")}</span><b>{amount(premium.toFixed())} USDT</b></div>
      <div className="form-row"><span>{t("到期保本价", "Break-even at expiry")}</span>
        <b>{result.threshold ? fmt(result.threshold.toFixed(), market.precision) + " " + market.quote : t("无正数保本价", "No positive break-even")}</b></div>
      <details>
        <summary>{t("试算到期损益", "Explore expiry P&L")} · {amount(quantity.toFixed())} {market.base}</summary>
        <label className="input-row"><span>{t("假设结算价", "Example settlement")}</span>
          <input inputMode="decimal" value={price} maxLength={24} placeholder={market.price}
            onKeyDown={event => { if (event.key === "Enter") event.preventDefault(); }} onChange={e => setPrice(e.target.value)} />
          <span>{market.quote}</span></label>
        <div className="form-row"><span>{t("到期净损益", "Net at expiry")}</span>
          <output className={pnl ? tone(pnl.toFixed()) : ""}>{pnl ? amount(pnl.toFixed()) + " USDT" : "—"}</output></div>
      </details>
    </>}
    <p className="ticket-hint">{t("买入后持有至到期。价差收入须覆盖权利金才能保本，同价到期损失全部权利金。",
      "Held to expiry. The payoff must cover the premium to break even. At the strike, the entire premium is lost.")}</p>
  </section>;
}
