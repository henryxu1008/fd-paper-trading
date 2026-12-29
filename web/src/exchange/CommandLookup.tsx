import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useT } from "./language";
import { checkedResult, idPattern, type Lookup } from "./pendingCommand";

// A second device may inspect a receipt without taking ownership of the
// original tab's pending command or storing the ID in browser history.
export function CommandLookup({ owner }: { owner: string }) {
  const t = useT();
  const [input, edit] = useState("");
  const id = input.trim().toLowerCase();
  const valid = idPattern.test(id);
  const query = useQuery({
    queryKey: ["exchange", "device-lookup", owner, id],
    enabled: false, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => {
      if (!valid) throw new Error("Invalid request ID");
      const { data } = await api.get<Lookup>("/exchange/commands/" + id, { signal, timeout: 9000 });
      return checkedResult(data, owner, id);
    },
  });
  return <details className="command-lookup">
    <summary>{t("跨设备核对", "Check another device’s request")}</summary>
    <p>{t("输入另一台设备上同一账户的原请求编号。仅查询回执，不会发送交易。",
      "Enter this account’s request ID from the other device. This only checks the receipt.")}</p>
    <form onSubmit={event => {
      event.preventDefault();
      if (valid && !query.isFetching) void query.refetch();
    }}>
      <input value={input} autoComplete="off" spellCheck={false} maxLength={40}
        aria-label={t("原请求编号", "Original request ID")} placeholder={t("原请求编号", "Original request ID")}
        onChange={event => edit(event.target.value)} />
      <button type="submit" className="outline" disabled={!valid || query.isFetching || query.isPaused}>
        {t("核对原请求", "Check original request")}
      </button>
    </form>
    <div role="status">{query.isFetching ? t("正在核对原请求…", "Checking the original request…")
      : query.isError || query.isPaused ? t("核对失败，请恢复连接后重试。", "Could not verify. Reconnect and try again.")
      : query.data ? <>{t("已核实原记录", "Original order confirmed")} <code>{query.data.id}</code> ·{" "}
        <Link className="gold" to="/wallet?tab=history">{t("查看流水", "View ledger")}</Link></>
      : query.data === null ? t("暂未查到回执，原操作仍可能生效。请勿重复操作，请回到原设备核对。",
        "No receipt yet. The request may still take effect. Do not repeat it. Check the original device.") : null}</div>
  </details>;
}
