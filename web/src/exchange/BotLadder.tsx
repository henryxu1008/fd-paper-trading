import { amount } from "./format";
import { useT } from "./language";
import type { CopyPlan } from "./types";

export function BotLadder({ rows }: { rows: NonNullable<CopyPlan["grid"]> }) {
  const t = useT();
  return <div className="bot-ladder">
    <table>
      <thead><tr>
        <th>{t("买入价", "Buy at")}</th>
        <th>{t("卖出价", "Sell at")}</th>
        <th>{t("网格持仓", "Grid position")}</th>
      </tr></thead>
      <tbody>{rows.slice().reverse().map(row => <tr key={row.buy}>
        <td className="up">{amount(row.buy)}</td>
        <td className="down">{amount(row.sell)}</td>
        <td>{Number(row.quantity) > 0 ? amount(row.quantity) :
          row.armed ? t("等待买入", "Awaiting buy") : t("未激活", "Inactive")}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}
