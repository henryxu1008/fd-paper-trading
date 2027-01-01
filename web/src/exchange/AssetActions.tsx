import { useSiteText } from "./TrialProvider";
import { Link } from "react-router-dom";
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

function ResetSteps({ wallet, close }: { wallet: Portfolio; close: () => void }) {
  const t = useT();
  const pending = wallet.active.filter(row => row.status === "PENDING").length;
  const holdings = wallet.holdings.length + wallet.active.length - pending;
  const plans = wallet.copies?.length ?? 0;
  const balances = wallet.currencies?.length ?? 0;
  if (!pending && !holdings && !plans && !balances) return null;
  return <ul className="reset-steps">
    {pending > 0 && <li><Link to="/wallet?tab=orders" onClick={close}>{t("管理挂单", "Manage open orders")} · {pending}</Link></li>}
    {holdings > 0 && <li><Link to={"/wallet?tab=" + (wallet.holdings.length ? "holdings" :
      wallet.active.some(r => r.product === "futures" && r.status === "ACTIVE") ? "futures" : "options")} onClick={close}>
      {t("持仓", "Positions")} · {holdings}</Link></li>}
    {plans > 0 && <li><Link to={wallet.copies?.some(p => p.origin === "strategy") ? "/strategies?tab=mine" :
      wallet.copies?.some(p => p.origin === "bot") ? "/bots?tab=mine" : "/copy-trading?tab=mine"} onClick={close}>
      {t("策略与跟单", "Strategies & copying")} · {plans}</Link></li>}
    {balances > 0 && <li>{t("请兑换为 USDT", "Convert to USDT")} · {wallet.currencies?.map(c => c.asset).join(", ")}</li>}
  </ul>;
}

function AssetForm({ wallet, sheet, close, initial }: { wallet: Portfolio; sheet: Sheet; close: () => void; initial?: string }) {
  const site = useSiteText();
  const t = useT();
  const { snapshot, busy, unavailable, stale, run, actionError } = useExchange();
  const [out, setOut] = useState(false);
  const [input, setInput] = useState(initial ?? "");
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
    sheet === "deposit" && qty.gte(1e9) ? t("每次增加账户额度需低于 10 亿 USDT。", "Add less than 1 billion USDT at a time.") :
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
    <p>{site?.("scope") ?? t("此操作只调整本机交易余额，不收付真实资金。", "This changes your local trading balance only. No real funds move.")}</p>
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
      <div className="form-row"><span>{crypto ? t("盘口参考", "Top of book") : t("站内固定汇率", "Fixed platform rate")}</span>
        <b>1 {src} ≈ {amount(rate.toFixed())} {dst}</b></div>
    </>}
    {reset ? <>
      <ResetSteps wallet={wallet} close={close} />
      <p>{t("重置也会停止公开你的站内成交。新一轮需要重新授权。", "Resetting also stops sharing your site fills. Sharing requires fresh consent in the new round.")}</p>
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
        <p>{crypto ? t("根据现货盘口估算兑换结果，已计入手续费。深度不足时只兑换可成交部分。",
          "The estimate includes fees. Available depth may limit the amount exchanged.") :
          t("从交易账户兑换，其他货币可随时换回 USDT。", "Convert from trading. Account currencies can be converted back to USDT.")}</p>
      </> : <div className="form-row"><span>{t("操作后资金账户", "Funding after")}</span>
        <b>{amount(new Money(funding).plus(sheet === "deposit" || fromTrade ? qty : qty.neg()).toFixed())} USDT</b></div>}
      {sheet === "transfer" && <>
        <div className="form-row"><span>{t("操作后交易账户", "Trading after")}</span>
          <b>{amount(new Money(wallet.available).plus(fromTrade ? qty.neg() : qty).toFixed())} USDT</b></div>
        <p>{t("内部划转不改变总权益和净损益。可交易余额还受保证金要求限制。",
          "Internal transfers leave equity and net P&L unchanged. Margin requirements can limit spending.")}</p>
      </>}
      {sheet === "deposit" && <p>{t("新增额度先计入资金账户，划入交易账户后才能下单。", "Account balance start in Funding. Move them to Trading before placing orders.")}</p>}
    </>}
    {(error || failed) && <p className="down" role="alert">{error || actionError ||
      t("操作未确认，请关闭窗口核对流水。", "Unconfirmed. Close to review the ledger.")}</p>}
    <button className="primary" type="submit" disabled={!allowed}>
      {sheet === "deposit" ? t("确认增加账户额度", "Confirm adding account balance") :
        sheet === "withdraw" ? t("确认扣减账户额度", "Confirm removing account balance") : reset ? t("确认重置", "Confirm reset") :
        convert ? t("确认兑换", "Confirm conversion") : t("确认划转", "Confirm transfer")}
    </button>
  </form>;
}

export function AssetActions({ wallet }: { wallet: Portfolio }) {
  const [sheet, setSheet] = useState<Sheet>();
  const [initial, prefill] = useState("");
  const funding = new Money(wallet.funding_account ?? 0);
  const latest = wallet.history.entries[0];
  const deposit = latest?.kind === "DEPOSIT" && latest.funding_change && validAssetAmount(latest.funding_change)
    ? Money.min(funding, latest.funding_change) : undefined;
  const t = useT();
  const choices = {
    deposit: [t("增加账户额度", "Add account balance"), IconArrowDownLeft],
    withdraw: [t("扣减账户额度", "Remove account balance"), IconArrowUpRight],
    transfer: [t("划转", "Transfer"), IconTransfer], convert: [t("兑换", "Convert"), IconArrowsExchange],
    reset: [t("重置账户额度", "Reset funds"), IconRefresh],
  } as const;
  const short: Partial<Record<Sheet,string>> = {
    deposit:t("增加额度","Add funds"), withdraw:t("扣减额度","Deduct"), reset:t("重置额度","Reset"),
  };
  return <div className="asset-actions">{(Object.keys(choices) as Sheet[]).map(key => {
    const [text, Icon] = choices[key];
    return <button key={key} aria-label={text} className={key === "deposit" ? "primary" : "outline"} onClick={() => { prefill(""); setSheet(key); }}>
      <Icon size={17} />{short[key] ? <><span className="wh-full">{text}</span><span className="wh-short">{short[key]}</span></> : text}</button>;
  })}
    {funding.gt(0) && <div className="funding-next">
      <span>{deposit?.gt(0) ? t("账户额度已入账", "Account balance credited") : t("资金账户", "Funding")} · {amount(funding.toFixed())} USDT</span>
      <button type="button" className="gold" onClick={() => {
        prefill((deposit ?? funding).toFixed()); setSheet("transfer");
      }}>{t("划入交易账户", "Move to trading")}</button>
    </div>}
    {latest?.kind === "TRANSFER_IN" && <div className="funding-next">
      <span>{t("交易可用", "Trading")} · {amount(wallet.risk?.spendable ?? wallet.available)} USDT</span>
      <Link className="gold" to="/markets">{t("选择交易品种", "Choose a market")}</Link>
      <Link to="/wallet?tab=history">{t("资金流水", "Ledger")}</Link>
    </div>}
    {sheet && <Dialog title={choices[sheet][0]} close={() => setSheet(undefined)}>
      <AssetForm key={wallet.user.id} wallet={wallet} sheet={sheet} initial={initial} close={() => setSheet(undefined)} />
    </Dialog>}
  </div>;
}
