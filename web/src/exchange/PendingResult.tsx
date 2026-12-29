import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconRefresh } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useT } from "./language";
import { mobileText } from "./locales/mobile";
import { canCoordinate, checkedResult, exclusive, isCurrent, type Lookup, type Receipt } from "./pendingCommand";
import type { Result } from "./types";

export function PendingResult({ receipt, unavailable, generation, current, finish }: {
  receipt: Receipt; unavailable: boolean; generation: number; current: () => boolean;
  finish: (result: Result | null) => void;
}) {
  const t = useT();
  const [confirm, setConfirm] = useState(false);
  const [resolving, setResolving] = useState(false);
  const [inconclusive, setInconclusive] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const ready = useRef(false);
  const { request_id, owner } = receipt;
  const path = "/exchange/commands/" + request_id;
  useEffect(() => { panel.current?.scrollIntoView?.({ block: "nearest" }); }, []);
  const query = useQuery<Result | null>({
    queryKey: ["exchange", "command", owner, request_id, generation],
    enabled: !unavailable && !resolving,
    retry: false, gcTime: 0,
    // A missing row can just mean the original transaction has not committed.
    refetchInterval: q => q.state.dataUpdateCount + q.state.errorUpdateCount < 3 ? 2500 : false,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Lookup>(path, { signal, timeout: 9000 });
      return checkedResult(data, owner, request_id);
    },
  });
  const busy = resolving || query.isFetching || query.isPaused || unavailable;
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
  async function resolve() {
    if (busy || !confirm || !missing) return;
    setConfirm(false);
    setResolving(true);
    const valid = () => ready.current && current() && isCurrent(receipt);
    const done = await exclusive(owner, async () => {
      if (!valid()) return false;
      const { data } = await api.post<Lookup>(path + "/resolve", { owner }, { timeout: 9000 });
      const result = checkedResult(data, owner, request_id, true);
      if (!valid()) return false;
      finish(result);
      return true;
    }).catch(() => false);
    setResolving(false);
    if (!done && valid()) setInconclusive(true);
  }
  return <section ref={panel} className="ex-alert command-recovery" aria-label={mobileText(t)("recovery")}>
    <span role="status">{unavailable ? t("等待恢复连接，原操作不会自动重发。", "Waiting for recovery. No automatic resubmission.")
      : resolving || query.isFetching ? t("正在核对原请求…", "Checking the original request…")
      : inconclusive ? t("服务未确认，仍待核对。请勿重复操作。", "Not confirmed by the server. Check again and do not repeat the action.")
      : readOnly && query.isSuccess && query.data ? t("已核实原记录", "Original order confirmed")
      : missing ? t("暂未查到记录，原操作仍可能生效。", "No record yet. The original request may still take effect.")
      : t("结果待核对，原操作不会自动重发。", "Unconfirmed result. No automatic resubmission.")}</span>
    <code>{request_id}</code>
    <button disabled={busy} onClick={() => { setInconclusive(false); void query.refetch(); }}><IconRefresh size={16} />
      {t("核对原请求", "Check original request")}</button>
    <Link to="/wallet?tab=history">{t("查看流水", "View ledger")}</Link>
    {missing && !readOnly && (!confirm
      ? <button disabled={busy} onClick={() => setConfirm(true)}>{t("已核对流水", "Ledger checked")}</button>
      : <>
        <span>{t("请勿重复操作。服务将核实原记录或关闭未入账的请求，已成交的订单不会撤销。",
          "Do not repeat the action. The server will verify a receipt or close an unposted request. Fills will stand.")}</span>
        <button disabled={busy} onClick={() => void resolve()}>{t("确认解除", "Resolve pending request")}</button>
        <button onClick={() => setConfirm(false)}>{t("取消", "Cancel")}</button>
      </>)}
  </section>;
}
