import { Navigate, useParams } from "react-router-dom";
import { useUI } from "../store/ui";
import PriceChart from "../components/PriceChart";
import OrderTicket from "../components/OrderTicket";
import PaperMarket from "../components/PaperMarket";
import { LOCAL_PAPER } from "../lib/localPaper";

export default function InstrumentPage() {
  const { symbol } = useParams<{ symbol: string }>();
  const activeAccountId = useUI((s) => s.activeAccountId);

  if (!symbol) return <div className="muted">No symbol.</div>;
  if (LOCAL_PAPER && symbol.toUpperCase().replace("/", "-") === "XAU-USD") {
    return <Navigate to="/markets?symbol=XAU-USD" replace />;
  }
  if (LOCAL_PAPER) return <PaperMarket symbol={symbol} accountId={activeAccountId} />;

  return (
    <div className="col">
      <PriceChart symbol={symbol} />
      <OrderTicket key={symbol} symbol={symbol} accountId={activeAccountId} />
    </div>
  );
}
