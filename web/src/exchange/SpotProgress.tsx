import { amount, utc } from "./format";
import { useT } from "./language";
import { policyName } from "./spotExecution";
import type { TradePlan } from "./types";

export function SpotProgress({ plan, active = true }: { plan?: TradePlan; active?: boolean }) {
  const t = useT();
  if (!plan?.time_in_force) return null;
  return <>
    <small>{policyName(plan, t)}
      {plan.twap_slices && <> · {plan.released_slices ?? 0}/{plan.twap_slices} · {plan.twap_interval}s</>}
      {active && plan.display_quantity && <> · {t("展示量", "Visible")} {amount(plan.visible_quantity)}</>}
    </small>
    {plan.queue && <small>{active ? <>{t("前方排队量", "Ahead")} {amount(plan.queue_ahead)}</> : t("模拟盘口排队", "Simulate queue priority")}</small>}
    {active && plan.next_at != null && <small>{t("下次释放", "Next slice")} {utc(plan.next_at)} UTC</small>}
  </>;
}

export function SpotTerms({ plan, active = false }: { plan?: TradePlan; active?: boolean }) {
  const t = useT();
  if (!plan?.time_in_force) return null;
  return <>
    <dt>{t("执行方式", "Execution")}</dt><dd>{policyName(plan, t)}</dd>
    {plan.queue && <><dt>{t("前方排队量", "Ahead")}</dt><dd>{amount(plan.queue_ahead)}</dd></>}
    {plan.display_quantity && <><dt>{t("每笔展示量", "Display size")}</dt><dd>{amount(plan.display_quantity)}</dd></>}
    {plan.twap_slices && <>
      <dt>{t("已释放 / 拆分笔数", "Released / slices")}</dt><dd>{plan.released_slices ?? 0} / {plan.twap_slices}</dd>
      <dt>{t("释放间隔", "Release interval")}</dt><dd>{plan.twap_interval} {t("秒", "sec")}</dd>
    </>}
    {plan.visible_quantity != null && <><dt>{t("展示量", "Visible")}</dt><dd>{amount(plan.visible_quantity)}</dd></>}
    {active && plan.next_at != null && <><dt>{t("下次释放", "Next slice")}</dt><dd>{utc(plan.next_at, true)} UTC</dd></>}
  </>;
}
