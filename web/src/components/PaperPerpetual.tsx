import { type FormEvent, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  actionRejection, isPendingAction, isQuantity, readPerpetual, sendPerpetual,
  type Action, type PendingAction, type PerpetualReceipt, type Scenario, type Side,
} from "../api/paperPerpetual";

const sideLabel = { LONG: "多仓", SHORT: "空仓" };
const scenarioLabel = { RESET: "基准", UP: "上涨", DOWN: "下跌" };
const receiptLabel = { OPEN: "开仓", CLOSE: "平仓", LIQUIDATION: "模拟强平" };
const journalLabel: Record<string, string> = {
  GRANT: "初始模拟金",
  OPEN_MARGIN: "锁定逐仓保证金",
  OPEN_FEE: "模拟开仓手续费",
  CLOSE_SETTLEMENT: "平仓结算",
  LIQUIDATION_SETTLEMENT: "强平结算",
};
const time = (utc: string) => new Date(utc).toLocaleString("zh-CN");
const actionLabel = (action: Action) => action.kind === "open" ? "开" + sideLabel[action.side] : action.kind === "close" ? "平仓" : "切换到" + scenarioLabel[action.scenario];

function readPending(key: string): PendingAction | null | "unavailable" {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return isPendingAction(parsed) ? parsed : "unavailable";
  } catch {
    return "unavailable";
  }
}

function clearMatchingPending(key: string, request: PendingAction) {
  const current = readPending(key);
  // A remount may have recovered the old request and already started a newer one.
  if (current && current !== "unavailable" && current.client_request_id === request.client_request_id) {
    sessionStorage.removeItem(key);
    return null;
  }
  return current;
}

export default function PaperPerpetual({ accountId }: { accountId: string }) {
  const storageKey = "fd-paper-perpetual-pending:" + accountId;
  const [pending, setPending] = useState(() => readPending(storageKey));
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [side, setSide] = useState<Side>("LONG");
  const [quantity, setQuantity] = useState("");
  const [leverage, setLeverage] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const query = useQuery({ queryKey: ["paper-perpetual", accountId], queryFn: ({ signal }) => readPerpetual(accountId, signal), retry: false, refetchInterval: 30000 });
  const data = query.data;
  const selectedLeverage = data?.market.leverage_options.includes(Number(leverage)) ? leverage : String(data?.market.leverage_options[0] ?? "");
  const disabled = busy || pending !== null || !data || query.isError || query.isFetching;
  const quoteUsable = data?.market.quote_state === "fresh";

  async function execute(action: Action, recover = false) {
    if (inFlight.current) return;
    // Check storage again: an outstanding operation may have been initiated by an earlier mount.
    const stored = readPending(storageKey);
    setPending(stored);
    if (stored === "unavailable" || (!recover && stored) || (recover && !stored)) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const request = stored ?? { ...action, client_request_id: crypto.randomUUID() };
      try {
        sessionStorage.setItem(storageKey, JSON.stringify(request));
        setPending(request);
      } catch {
        setError("不能保存原操作编号，未发送本次请求。");
        return;
      }
      try {
        const response = await sendPerpetual(accountId, request);
        // Replays may carry the original snapshot. Only GET supplies current account state.
        setPending(clearMatchingPending(storageKey, request));
        setNotice(response.receipt ? receiptLabel[response.receipt.kind] + "已确认，见下方回执。" :
          "模拟情景已确认，见当前标记价。");
        if (request.kind === "open") setQuantity("");
      } catch (resultError) {
        const rejection = actionRejection(resultError);
        if (rejection) {
          try {
            setPending(clearMatchingPending(storageKey, request));
            setError(rejection);
          } catch {
            setError("无法清除恢复标记，暂不允许新操作。");
          }
        } else {
          setError("未能确认操作结果。请先查看最新账本，需要时用原编号恢复；不会自动重发。");
        }
      } finally {
        await query.refetch();
      }
    } catch {
      setError("无法生成本次操作的安全编号，未发送请求。");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  function open(event: FormEvent) {
    event.preventDefault();
    if (disabled || !quoteUsable) return;
    if (!isQuantity(quantity)) {
      setError("请输入大于零的 BTC 数量，最多 6 位小数，例如 0.02。");
      return;
    }
    void execute({ kind: "open", side, quantity, leverage: Number(selectedLeverage) });
  }

  const scenario = (target: Scenario) => void execute({ kind: "scenario", scenario: target });
  const position = data?.position;
  // Service sequence is authoritative, including entries sharing the same timestamp.
  const receipts = data?.receipts ?? [];
  const journal = data?.journal ?? [];

  return <section className="paper-terminal pp-terminal" aria-label="模拟永续交易">
    <header className="pt-ribbon">
      <div><span className="pt-mode">PAPER · 模拟永续</span><h1>BTC/USDT</h1>
        <p>固定合成行情 · USDT 逐仓 · 独立于现货余额 · 不涉及真实资金</p></div>
      {data && <dl aria-label="模拟 USDT 钱包">
        <div><dt>可用余额</dt><dd>{data.wallet.available} USDT</dd></div>
        <div><dt>锁定保证金</dt><dd>{data.wallet.reserved} USDT</dd></div>
        <div><dt>模拟权益</dt><dd>{data.wallet.equity} USDT</dd></div>
      </dl>}
    </header>

    {query.isPending && <p role="status">正在读取模拟永续账户。</p>}
    {query.isError && <div className="pt-quotes"><p role="alert">无法读取最新永续账户，暂不能发起新操作。</p>
      <button type="button" onClick={() => void query.refetch()} disabled={busy || query.isFetching}>重新读取</button></div>}
    {(pending || error || notice) && <section className="pt-quotes pp-message" aria-label="永续操作状态">
      {pending === "unavailable" && <p role="alert">无法读取恢复记录；为防重复，暂不能提交。</p>}
      {pending && pending !== "unavailable" && <>
        <p>{busy ? "正在处理：" : "有一笔操作待确认："}{actionLabel(pending)}。</p>
        {!busy && <button type="button" onClick={() => void execute(pending, true)}>按原编号恢复</button>}
      </>}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
    </section>}

    {data && <>
      <div className="pp-trade">
        <section className="pt-quotes">
          <h2>逐仓持仓</h2>
          {position ? <dl className="pp-details">
            <div><dt>方向 / 杠杆</dt><dd>{sideLabel[position.side]} · {position.leverage}×</dd></div>
            <div><dt>数量</dt><dd>{position.quantity} BTC</dd></div>
            <div><dt>开仓价</dt><dd>{position.entry_price} USDT</dd></div>
            <div><dt>逐仓保证金</dt><dd>{position.isolated_margin} USDT</dd></div>
            <div><dt>未实现盈亏</dt><dd>{position.unrealized_pnl} USDT</dd></div>
            <div><dt>模拟强平价</dt><dd>{position.liquidation_price === null ? "无正值触发价" : position.liquidation_price + " USDT"}</dd></div>
          </dl> : <p>当前账户没有模拟永续持仓。</p>}
        </section>

        <section className="pt-quotes">
          <h2>模拟标记价</h2>
          <p className="pp-mark">{data.market.mark_price} USDT</p>
          <p>当前：{scenarioLabel[data.market.scenario]}。选择情景会更新标记价，触及强平线会由系统执行模拟强平。</p>
          {!quoteUsable && <p role="status">报价已过期或不可用。可点击情景（含当前情景）更新，再开仓或平仓。</p>}
          <div className="pp-buttons" aria-label="标记价情景">
            {(["RESET", "UP", "DOWN"] as const).map(value => <button type="button" key={value}
              disabled={disabled} aria-pressed={value === data.market.scenario} onClick={() => scenario(value)}>{scenarioLabel[value]}</button>)}
          </div>
        </section>

        <section className="pt-quotes">
          <h2>永续交易单</h2>
          {position ? <><p>按当前模拟标记价平掉整笔{sideLabel[position.side]}。</p>
            <button className="primary" type="button" disabled={disabled || !quoteUsable} onClick={() => void execute({ kind: "close", position_id: position.id })}>平仓</button></>
            : <form className="pp-form" onSubmit={open}>
              <fieldset disabled={disabled || !quoteUsable}>
                <legend>开仓方向</legend>
                <div className="pp-buttons">
                  <label><input type="radio" name="perp-side" checked={side === "LONG"} onChange={() => setSide("LONG")} /> 做多</label>
                  <label><input type="radio" name="perp-side" checked={side === "SHORT"} onChange={() => setSide("SHORT")} /> 做空</label>
                </div>
                <label>数量（BTC）<input inputMode="decimal" value={quantity} onChange={e => setQuantity(e.target.value)} placeholder="例如 0.02" required /></label>
                <label>逐仓杠杆<select value={selectedLeverage} onChange={e => setLeverage(e.target.value)}>
                  {data.market.leverage_options.map(n => <option key={n} value={n}>{n}×</option>)}
                </select></label>
                <p>最小步长 {data.market.quantity_step} BTC。按提交时的模拟标记价开仓。</p>
                <button className="primary" type="submit">开{sideLabel[side]}</button>
              </fieldset>
            </form>}
        </section>
      </div>
      <section className="pt-ledger pp-ledger">
        <div><h2>最近 50 条永续交易回执</h2>
          {!receipts.length ? <p>暂无开仓、平仓或模拟强平记录。</p> :
            <ul>{receipts.map(receipt => <Receipt key={receipt.id} receipt={receipt} />)}</ul>}
        </div>
        <div><h2>模拟钱包流水</h2><p>用户模拟永续钱包共用，显示最近 50 条，按入账从新到旧。金额单位：USDT。</p>
          {!journal.length ? <p>暂无模拟钱包流水。</p> :
            <ul>{journal.map(entry => <li key={entry.id}>
              <strong>{Object.prototype.hasOwnProperty.call(journalLabel, entry.kind) ? journalLabel[entry.kind] : entry.kind}</strong>
              <span>{entry.amount} · 余额 {entry.balance_after}</span><time dateTime={entry.occurred_at}>{time(entry.occurred_at)}</time>
            </li>)}</ul>}
        </div>
      </section>
    </>}
  </section>;
}

function Receipt({ receipt }: { receipt: PerpetualReceipt }) {
  return <li>
    <strong>{receiptLabel[receipt.kind]} · {sideLabel[receipt.side]}</strong>
    <span>{receipt.quantity} BTC @ {receipt.price} USDT；手续费 {receipt.fee} USDT
      {receipt.kind !== "OPEN" && "；已实现盈亏 " + receipt.realized_pnl + " USDT"}</span>
    <time dateTime={receipt.occurred_at}>{time(receipt.occurred_at)}</time>
  </li>;
}
