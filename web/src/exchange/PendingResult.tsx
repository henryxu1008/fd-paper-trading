import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconRefresh } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useT } from "./language";
import { mobileText } from "./locales/mobile";
import { canCoordinate, exclusive, isCurrent, validResult, type Receipt } from "./pendingCommand";
import type { Result } from "./types";

type Lookup = { owner_id: string; request_id: string; result: Result | null };

export function PendingResult({ receipt, unavailable, generation, current, finish }: {
  receipt: Receipt; unavailable: boolean; generation: number; current: () => boolean;
  finish: (result: Result | null) => void;
}) {
  const t = useT();
  const [confirm, setConfirm] = useState(false);
  const ready = useRef(false);
  const { request_id, owner } = receipt;
  const query = useQuery<Result | null>({
    queryKey: ["exchange", "command", owner, request_id, generation],
    enabled: !unavailable,
    retry: false, gcTime: 0,
    // A missing row can just mean the original transaction has not committed.
    refetchInterval: q => q.state.dataUpdateCount + q.state.errorUpdateCount < 3 ? 2500 : false,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Lookup>("/exchange/commands/" + request_id, { signal, timeout: 9000 });
      if (data?.request_id !== request_id || data.owner_id !== owner ||
          (data.result !== null && (!validResult(data.result) || !data.result.replayed)))
        throw new Error("Receipt mismatch");
      return data.result;
    },
  });
  const busy = query.isFetching || query.isPaused || unavailable;
  const readOnly = !canCoordinate();
  const missing = query.isSuccess && query.data === null;
  useLayoutEffect(() => {
    ready.current = !unavailable;
    if (unavailable || query.isError) setConfirm(false);
    return () => { ready.current = false; };
  }, [unavailable, query.isError]);
  useEffect(() => {
    const result = query.data;
    if (!result || unavailable || readOnly) return;
    void exclusive(owner, async () => {
      if (!ready.current || !current() || !isCurrent(receipt)) return false;
      finish(result);
      return true;
    }).catch(() => { /* Preserve the selector for a later verification. */ });
  }, [query.data, query.dataUpdatedAt, unavailable, receipt, finish, owner, readOnly, current]);
  return <section className="ex-alert command-recovery" aria-label={mobileText(t)("recovery")}>
    <span role="status">{unavailable ? t("等待恢复连接，原操作不会自动重发。", "Waiting for recovery. No automatic resubmission.")
      : query.isFetching ? t("正在核对原请求…", "Checking the original request…")
      : readOnly && query.isSuccess && query.data ? t("已核实原记录", "Original order confirmed")
      : missing ? t("暂未查到记录，原操作仍可能生效。", "No record yet. The original request may still take effect.")
      : t("结果待核对，原操作不会自动重发。", "Unconfirmed result. No automatic resubmission.")}</span>
    <code>{request_id}</code>
    <button disabled={busy} onClick={() => void query.refetch()}><IconRefresh size={16} />
      {t("核对原请求", "Check original request")}</button>
    <Link to="/wallet?tab=history">{t("查看流水", "View ledger")}</Link>
    {missing && !readOnly && (!confirm
      ? <button disabled={busy} onClick={() => setConfirm(true)}>{t("已核对流水", "Ledger checked")}</button>
      : <>
        <span>{t("解除后请勿重复操作，原请求仍可能入账。", "Avoid repeating this action after clearing. It may still settle.")}</span>
        <button disabled={busy} onClick={async () => {
          setConfirm(false);
          // A second tab might still be awaiting the original response.
          const done = await exclusive(owner, async () => {
            if (!ready.current || !current() || !isCurrent(receipt)) return false;
            const final = await query.refetch();
            if (!final.isSuccess || !ready.current || !current() || !isCurrent(receipt)) return false;
            finish(final.data);
            return true;
          }).catch(() => false);
          if (!done && ready.current && current() && isCurrent(receipt)) void query.refetch();
        }}>{t("确认解除", "Clear pending result")}</button>
        <button onClick={() => setConfirm(false)}>{t("取消", "Cancel")}</button>
      </>)}
  </section>;
}
