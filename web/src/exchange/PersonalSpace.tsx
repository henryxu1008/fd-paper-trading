import { useQuery } from "@tanstack/react-query";
import { IconRefresh } from "@tabler/icons-react";
import { api } from "../api/client";
import { useT } from "./language";
import { Loading } from "./ui";
import "./personal-space.css";

interface Usage { used: number; limit: number }
interface Workspace {
  id: string;
  owner_id: string;
  resources: { streams: Usage; compute: Usage; exports: Usage };
  plans: Usage;
  orders: { per_second: number; burst: number };
}

function Gauge({ title, usage }: { title: string; usage: Usage }) {
  return <div className="space-usage">
    <span>{title}</span>
    <meter min={0} max={usage.limit} value={usage.used} aria-label={title} />
    <b className={usage.used >= usage.limit ? "gold" : undefined}>{usage.used} / {usage.limit}</b>
  </div>;
}

export function PersonalSpace({ owner }: { owner: string }) {
  const t = useT();
  const query = useQuery({
    queryKey: ["exchange", "workspace", owner], gcTime: 0, refetchInterval: 15000, retry: false,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Workspace>("/exchange/workspace", { signal, timeout: 9000 });
      if (data.owner_id !== owner) throw new Error("Workspace changed");
      return data;
    },
  });
  const value = query.data;
  const retry = () => void query.refetch();
  return <section className="personal-space" aria-label={t("个人空间", "Personal workspace")}>
    <div className="space-heading">
      <h2>{t("个人空间", "Personal workspace")}</h2>
      <button type="button" disabled={query.isFetching} onClick={retry}>
        <IconRefresh size={15} /> {t("更新用量", "Refresh usage")}
      </button>
    </div>
    {query.isError || query.isPaused
      ? <p role="alert">{t("无法读取当前账户用量", "Account usage unavailable")}</p>
      : !value ? <Loading /> : <>
        <div className="space-id">{t("空间编号", "Workspace ID")} <code>{value.id}</code></div>
        <h3>{t("当前并发占用", "Current usage")}</h3>
        <Gauge title={t("私有行情连接", "Private streams")} usage={value.resources.streams} />
        <Gauge title={t("计算任务", "Compute jobs")} usage={value.resources.compute} />
        <Gauge title={t("文件导出", "File exports")} usage={value.resources.exports} />
        <Gauge title={t("使用预算的计划", "Funded plans")} usage={value.plans} />
        <div className="space-rate">{t("交易指令额度", "Order rate")} · {
          t("每秒 {rate} 次，最多突发 {burst} 次", "{rate}/s, burst of {burst}")
            .replace("{rate}", String(value.orders.per_second)).replace("{burst}", String(value.orders.burst))}</div>
        <p>{t("同一账户的各个窗口共享额度。计算、导出与交易分别计数。",
          "Tabs share account limits. Compute jobs, exports and orders have separate quotas.")}</p>
      </>}
  </section>;
}
