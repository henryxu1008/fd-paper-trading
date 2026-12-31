import { Link } from "react-router-dom";
import { useT } from "./language";
import { connectionText } from "./locales/connections";
import { pages } from "./routes";
import { useTrial } from "./TrialProvider";

export function OrderViews({ local, symbol }: { local: boolean; symbol?: string }) {
  const t = useT();
  const trial = useTrial();
  const suffix = symbol ? "?symbol=" + encodeURIComponent(symbol) : "";
  return <nav className="category-tabs order-views" aria-label={t("订单视图", "Order views")}>
    <Link aria-current={local ? "page" : undefined} to={pages.orders + suffix}>
      {trial === false ? connectionText(t)("local") : t("练习订单", "Practice orders")}</Link>
    <Link aria-current={!local ? "page" : undefined} to={pages.orderCenter + suffix}>{t("统一订单", "Unified orders")}</Link>
  </nav>;
}
