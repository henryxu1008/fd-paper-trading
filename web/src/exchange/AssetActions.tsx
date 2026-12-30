import { useSiteText } from "./TrialProvider";
import { useState, type FormEvent } from "react";
import { IconArrowsExchange, IconArrowDownLeft, IconArrowUpRight, IconRefresh, IconTransfer } from "@tabler/icons-react";
import Decimal from "decimal.js";
import { useExchange } from "./data";
import { Dialog } from "./Dialog";
import { amount } from "./format";
import { useT } from "./language";
import type { AssetRequest, Portfolio } from "./types";

type Sheet = "deposit" | "withdraw" | "transfer" | "convert" | "reset";
const Money = Decimal.clone({ precision: 36 });
export const validAssetAmount = (input: string) => /^(?:0|[1-9]\d{0,14})(?:\.\d{1,8})?$/.test(input) && new Money(input).gt(0);

function AssetForm({ wallet, sheet, close }: { wallet: Portfolio; sheet: Sheet; close: () => void }) {
  const site = useSiteText();
  const t = useT();
  const { snapshot, busy, unavailable, stale, run, actionError } = useExchange();
  const [out, setOut] = useState(false);
  const [input, setInput] = useState("");
  const [src, setSrc] = useState("USDT");
  const [dst, setDst] = useState("USD");
  const [confirmation, setConfirmation] = useState("");
  const [sequence] = useState(wallet.sequence);
  const [failed, setFailed] = useState(false);
  const reset = sheet === "reset";
  const convert = sheet === "convert";
  const rates = snapshot?.rules.rates ?? {};
  const markets = snapshot?.markets.filter(m => m.category === "crypto") ?? [];
  const sources = ["USDT", ...(wallet.currencies?.map(v => v.asset) ?? []),
    ...wallet.holdings.filter(h => Number(h.available) > 0 && markets.some(m => m.symbol === h.symbol))
      .map(h => h.symbol.slice(0, -4))];
  const targets = [...Object.keys(rates), ...markets.map(m => m.base)].filter(item =>
    item !== src && (src === "USDT" || item === "USDT" || (rates[src] && rates[item])));
  const crypto = markets.find(m => m.base === src || m.base === dst);
  const fromTrade = sheet === "transfer" && out;
  const funding = wallet.funding_account ?? "0";
  const sourceBalance = src === "USDT" ? (wallet.risk?.spendable ?? wallet.available) :
    wallet.currencies?.find(row => row.asset === src)?.amount ??
    wallet.holdings.find(row => row.symbol === src + "USDT")?.available ?? "0";
  const available = convert ? sourceBalance : fromTrade ? (wallet.risk?.spendable ?? wallet.available) : funding;
  const buy = src === "USDT";
  const rate = crypto ? buy ? Number(crypto.ask) > 0 ? new Money(1).div(crypto.ask) : new Money(0) : new Money(crypto.bid) :
    new Money(rates[dst] ?? "0").div(rates[src] ?? "1");
  const qty = validAssetAmount(input) ? new Money(input) : new Money(0);
  const beforeFee = qty.mul(rate);
  const fee = crypto ? new Money(snapshot?.rules.spot_fee ?? "0") : new Money(0);
  const receive = (buy ? beforeFee.div(fee.plus(1)) : beforeFee.mul(new Money(1).minus(fee)))
    .toDecimalPlaces(crypto && buy ? 6 : 8, Decimal.ROUND_DOWN);
  const notional = crypto ? (buy ? qty : beforeFee) : qty.div(rates[src] ?? "1");
  const blocked = wallet.holdings.length || wallet.active.length || wallet.copies?.length || wallet.currencies?.length;
  const error = reset ? blocked ? t("请先清空持仓和委托，结束跟单，将其他货币换回 USDT。", "Close positions and orders, exit copies and convert currencies first.") :
    sequence !== wallet.sequence ? t("账户已更新，重新打开后再确认。", "Balances changed. Reopen to confirm.") : "" :
    convert && (!snapshot || stale || !targets.includes(dst) || (crypto && !crypto.open)) ?
      t("暂无可用报价。", "Quote unavailable.") :
    input && !validAssetAmount(input) ? t("请输入正数，最多 8 位小数。", "Enter a positive amount with up to 8 decimals.") :
    sheet === "deposit" && qty.gte(1e9) ? t("单次充值需低于 10 亿 USDT。", "Deposit less than 1 billion USDT at a time.") :
    sheet !== "deposit" && qty.gt(available) ? t("可用余额不足。", "Insufficient balance.") :
    convert && input && crypto && !buy && qty.decimalPlaces() > 6 ? t("现货数量最多 6 位小数。", "Use up to 6 decimals for spot.") :
    convert && input && notional.lt(10) && !(dst === "USDT" && qty.eq(available)) ?
      t("最低等值 10 USDT，零头可全部换回。", "Minimum 10 USDT, or convert all residual funds back.") : "";
  const allowed = !error && !unavailable && !busy && (reset ? confirmation === "RESET" : validAssetAmount(input));
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!allowed) return;
    const request: AssetRequest = sheet === "convert" ?
      { operation: "convert", from_asset: src, to_asset: dst, amount: input, quoted_at: snapshot!.time } :
      sheet === "reset" ? { operation: "reset", expected_sequence: sequence!, confirm: "RESET" } :
      { operation: sheet === "transfer" ? out ? "transfer_out" : "transfer_in" : sheet, amount: input };
    if (await run({ action: "asset", ...request }) !== "rejected") close();
    else setFailed(true);
  }
  const trading = t("交易账户", "Trading");
  const funds = t("资金账户", "Funding");
  return <form className="money-form" onSubmit={submit}>
    <p>{site?.("scope") ?? t("仅限本机模拟练习，不收付真实资金。", "Local simulation only. No real payments.")}</p>
    {sheet === "transfer" && <button className="transfer-route" type="button" aria-label={t("切换划转方向", "Reverse transfer")}
      onClick={() => { setOut(!out); setInput(""); }}>
      {out ? trading : funds}<IconArrowsExchange size={22} />{out ? funds : trading}
    </button>}
    {convert && <>
      <label className="form-row">{t("从", "From")}
        <select value={src} onChange={e => {
          setSrc(e.target.value); setDst(e.target.value === "USDT" ? "USD" : "USDT"); setInput("");
        }}>{sources.map(k => <option key={k}>{k}</option>)}</select>
      </label>
      <label className="form-row">{t("兑换为", "To")}
        <select value={dst} onChange={e => setDst(e.target.value)}>{targets.map(k => <option key={k}>{k}</option>)}</select>
      </label>
      <div className="form-row"><span>{crypto ? t("盘口参考", "Top of book") : t("固定教学汇率", "Fixed practice rate")}</span>
        <b>1 {src} ≈ {amount(rate.toFixed())} {dst}</b></div>
    </>}
    {reset ? <>
      <div className="form-row"><span>{t("重置后交易账户", "Trading after reset")}</span>
        <b>{amount(wallet.grant ?? snapshot?.rules.grant)} USDT</b></div>
      <p>{t("资金账户将归零，累计损益重新计算。历史流水和关注列表保留。输入 RESET 确认。", "Funding resets to zero and P&L restarts. History and watchlists remain. Type RESET to confirm.")}</p>
      <label className="input-row"><span>{t("输入确认词", "Confirmation")}</span><input value={confirmation}
        placeholder="RESET" autoComplete="off" onChange={e => setConfirmation(e.target.value)} /></label>
    </> : <>
      <div className="form-row"><span>{convert ? t("可兑换", "Available") :
        (fromTrade ? trading : funds) + t("余额", " balance")}</span><b>{amount(available)} {src}</b></div>
      <label className="input-row"><span>{t("金额", "Amount")}</span>
        <input inputMode="decimal" value={input} maxLength={24} onChange={e => setInput(e.target.value.trim())}
          placeholder="0.00" /><span>{src}</span></label>
      {sheet !== "deposit" && <div className="percentages">
        {[25, 50, 75, 100].map(v => <button key={v} type="button" onClick={() =>
          setInput(new Money(available).mul(v).div(100).toDecimalPlaces(crypto && !buy ? 6 : 8, Decimal.ROUND_DOWN).toFixed())}>{v}%</button>)}
      </div>}
      {convert ? <>
        <div className="form-row"><span>{t("预计收到", "Est. received")}</span><b>{amount(receive.toFixed())} {dst}</b></div>
        <p>{crypto ? t("按现货市价逐档模拟成交，估算含手续费。深度不足时只兑换可成交部分。",
          "Simulated spot fills include fees. Depth may limit the amount exchanged.") :
          t("从交易账户兑换，其他货币可随时换回 USDT。", "Convert from trading. Practice currencies can be converted back to USDT.")}</p>
      </> : <div className="form-row"><span>{t("操作后资金账户", "Funding after")}</span>
        <b>{amount(new Money(funding).plus(sheet === "deposit" || fromTrade ? qty : qty.neg()).toFixed())} USDT</b></div>}
      {sheet === "deposit" && <p>{t("模拟充值记入资金账户，划转至交易账户后可下单。", "Transfer practice deposits from funding to trading before placing orders.")}</p>}
    </>}
    {(error || failed) && <p className="down" role="alert">{error || actionError ||
      t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
    <button className="primary" type="submit" disabled={!allowed}>
      {sheet === "deposit" ? t("确认模拟充值", "Confirm practice deposit") : sheet === "withdraw" ?
        t("确认模拟提现", "Confirm practice withdrawal") : reset ? t("确认重置", "Confirm reset") :
        convert ? t("确认兑换", "Confirm conversion") : t("确认划转", "Confirm transfer")}
    </button>
  </form>;
}

export function AssetActions({ wallet }: { wallet: Portfolio }) {
  const [sheet, setSheet] = useState<Sheet>();
  const t = useT();
  const choices = {
    deposit: [t("模拟充值", "Deposit"), IconArrowDownLeft], withdraw: [t("模拟提现", "Withdraw"), IconArrowUpRight],
    transfer: [t("划转", "Transfer"), IconTransfer], convert: [t("兑换", "Convert"), IconArrowsExchange],
    reset: [t("重置练习金", "Reset funds"), IconRefresh],
  } as const;
  return <div className="asset-actions">{(Object.keys(choices) as Sheet[]).map(key => {
    const [text, Icon] = choices[key];
    return <button key={key} className={key === "deposit" ? "primary" : "outline"} onClick={() => setSheet(key)}>
      <Icon size={17} />{text}</button>;
  })}
    {sheet && <Dialog title={choices[sheet][0]} close={() => setSheet(undefined)}>
      <AssetForm wallet={wallet} sheet={sheet} close={() => setSheet(undefined)} />
    </Dialog>}
  </div>;
}
