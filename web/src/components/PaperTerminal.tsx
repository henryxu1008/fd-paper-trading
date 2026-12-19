import { Link } from "react-router-dom";
import { useAccountSummary, useOrders, usePositions } from "../api/hooks";
import { useQuote } from "../realtime/useRealtime";
import PriceChart from "./PriceChart";
import OrderTicket from "./OrderTicket";
import "./PaperTerminal.css";

interface Props { symbol: string; accountId: string | null; mobile?: boolean }

export default function PaperTerminal({ symbol, accountId, mobile = false }: Props) {
  const quote = useQuote(symbol);
  const account = useAccountSummary(accountId);
  const orders = useOrders(accountId);
  const positions = usePositions(accountId);
  return (
    <section className="paper-terminal" aria-label="模拟现货交易终端">
      <header className="pt-ribbon">
        <div><span className="pt-mode">PAPER · 现货模拟</span><h1>{symbol}</h1>
          <p>本地合成行情 · 无真实资金 · 不连接交易所</p></div>
        <dl>
          <div><dt>虚拟账户</dt><dd>{!accountId ? "未选择" : account.data?.name ?? "状态待确认"}</dd></div>
          <div><dt>可用现金</dt><dd>{account.data ? `${account.data.cash_balance} ${account.data.currency}` : "—"}</dd></div>
        </dl>
      </header>
      <div className="pt-grid">
        <section className="pt-chart" aria-label="模拟价格图"><PriceChart key={symbol} symbol={symbol} height={mobile ? 238 : 400} /></section>
        <section className="pt-quotes" aria-label="模拟买卖报价">
          <h2>买卖报价</h2>
          <dl>
            <div><dt>买价</dt><dd className="pt-bid">{quote?.bid ?? "—"}</dd></div>
            <div><dt>卖价</dt><dd className="pt-ask">{quote?.ask ?? "—"}</dd></div>
          </dl>
          <p>{quote ? "最近收到的模拟报价，不是市场实时报价。" : "暂未收到模拟报价。"}</p>
          <p className="pt-depth">暂无盘口深度来源，不展示挂单档位或数量。</p>
        </section>
        <section className="pt-ticket" aria-label="模拟下单">
          <OrderTicket key={symbol} symbol={symbol} accountId={accountId} />
        </section>
      </div>
      <section className="pt-ledger" aria-label="账户持仓与委托摘要">
        <div><h2>账户持仓</h2>
          {!accountId ? <p>选择虚拟账户后查看持仓。</p> : positions.isError ? <p>暂时无法读取持仓。</p> : positions.isPending ? <p>正在读取持仓。</p> :
            !positions.data?.length ? <p>暂无持仓。</p> : <ul>{positions.data.slice(0, 5).map(position => <li key={position.id}><strong>{position.symbol}</strong><span>{position.quantity}</span></li>)}</ul>}
        </div>
        <div><h2>账户委托</h2>
          {!accountId ? <p>选择虚拟账户后查看委托。</p> : orders.isError ? <p>暂时无法读取委托。</p> : orders.isPending ? <p>正在读取委托。</p> :
            !orders.data?.length ? <p>暂无委托。</p> : <ul>{orders.data.slice(0, 5).map(order => <li key={order.id}><strong>{order.symbol} · {order.side}</strong><span>{order.status}</span></li>)}</ul>}
          {!mobile && <Link to="/orders">完整委托与撤单 →</Link>}
        </div>
      </section>
    </section>
  );
}
