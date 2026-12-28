import { isAxiosError } from "axios";
import { insightsText } from "./locales/insights";
import { serviceDeskText } from "./locales/serviceDesk";
import { useSessionMutation } from "./sessionMutation";
import { IconDownload } from "@tabler/icons-react";
import { api } from "../api/client";
import { useT, type Translate } from "./language";

export function downloadBlob(data: Blob, name: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(data);
  link.download = "fd-paper-" + name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function exportError(error: unknown, t: Translate, report?: string) {
  if (isAxiosError(error) && error.response?.status === 409) {
    if (report === "admin/analytics") return serviceDeskText(t)("changed");
    if (report === "review") return insightsText(t)("evidence_gap");
  }
  return isAxiosError(error) && error.response?.status === 429
    ? t("导出额度已用完，请稍后重试。", "Export limit reached. Try again shortly.")
    : t("导出失败", "Export failed");
}

export function CsvButton({ report, params, name = report, disabled = false }: {
  report: "orders" | "review" | "history" | "admin/audit" | "admin/analytics";
  params: Record<string, string | number | undefined>;
  name?: string; disabled?: boolean;
}) {
  const t = useT();
  const download = useSessionMutation({
    mutationFn: async () => {
      const csv = await api.get<Blob>("/exchange/" + report + ".csv", {
        params, responseType: "blob", timeout: 30000,
      });
      return csv.data;
    },
    onSuccess: data => downloadBlob(data, name + ".csv"),
  });
  return <>
    <button className="outline" disabled={disabled || download.isPending} onClick={() => download.mutate()}>
      <IconDownload size={16} />{t("导出 CSV", "Export CSV")}
    </button>
    {download.isError && <span className="down" role="alert">{exportError(download.error, t, report)}</span>}
  </>;
}
