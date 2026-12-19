import { useSearchParams } from "react-router-dom";
import PaperTerminal from "./PaperTerminal";
import PaperPerpetual from "./PaperPerpetual";

export default function PaperMarket({ symbol, accountId, mobile }: { symbol: string; accountId: string | null; mobile?: boolean }) {
  const [params, setParams] = useSearchParams();
  const perpetual = params.get("market") === "perpetual";
  const select = (next: boolean) => {
    if (next === perpetual) return;
    const updated = new URLSearchParams(params);
    if (next) updated.set("market", "perpetual");
    else updated.delete("market");
    setParams(updated);
  };
  return <div className="paper-terminal">
    <nav className="pp-market pp-buttons" aria-label="模拟市场">
      <button type="button" aria-pressed={!perpetual} onClick={() => select(false)}>模拟现货</button>
      <button type="button" aria-pressed={perpetual} onClick={() => select(true)}>模拟永续</button>
    </nav>
    {perpetual ? accountId ? <PaperPerpetual key={accountId} accountId={accountId} /> :
      <section className="pt-quotes"><h2>BTC/USDT 模拟永续</h2><p>请先选择一个模拟账户。</p></section>
      : <PaperTerminal symbol={symbol} accountId={accountId} mobile={mobile} />}
  </div>;
}
