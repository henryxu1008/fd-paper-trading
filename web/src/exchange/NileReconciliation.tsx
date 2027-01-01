import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { errorCode, localError, useT } from "./language";
import { nileText } from "./locales/nile";
import type { ClaimState, NileClaim } from "./NileDeposits";
import { NileWithdrawalQueue } from "./NileWithdrawals";
import { pages } from "./routes";
import { Loading } from "./ui";
import { Protected, Table } from "./Wallet";
import "./funding.css";

type Item = NileClaim & { user_id: string; email: string; address: string };
type Report = { enabled: false } | { enabled: true; items: Item[]; total_credited: string; next: number | null };
type Recheck = { chain_state: ClaimState; chain_amount: string; ledger_amount: string; matches: boolean };
const endpoint = "/exchange/admin/funding/nile";

function ReportPage({ owner }: { owner: string }) {
  const t = useT(), w = nileText(t);
  const [pagesSeen, setPagesSeen] = useState<number[]>([0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [check, setCheck] = useState<{ tx: string; result: Recheck }>();
  const offset = pagesSeen.at(-1) ?? 0;
  const report = useQuery({
    queryKey: ["exchange", "admin", "funding", "nile", owner, offset], retry: false,
    queryFn: async ({ signal }) => (await api.get<Report>(endpoint, { signal, params: { offset } })).data,
  });

  async function reconcile(row: Item) {
    if (busy) return;
    setBusy(true);
    setCheck(undefined);
    setError("");
    try {
      const path = endpoint + "/" + encodeURIComponent(row.user_id) + "/" + encodeURIComponent(row.tx_id);
      const { data } = await api.get<Recheck>(path, { timeout: 12000 });
      setCheck({ tx: row.tx_id, result: data });
    } catch (err) {
      setError(errorCode(err) === "tron_unavailable" ? w("tron_unavailable") : localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  const data = report.data;
  return <>
    <p>{w("testOnly")}</p>
    {!data ? <Loading retry={report.isError ? report.refetch : undefined} /> :
      !data.enabled ? <p>{w("unavailable")}</p> : <section className="panel activity">
        <div className="page-top operator-tools"><strong>{w("total")} · {data.total_credited}</strong></div>
        {error && <p className="down" role="alert">{error}</p>}
        {check && <div className="operator-tools" role="status">
          <code>{check.tx.slice(0, 12)}…</code>{" · "}{w(check.result.chain_state)}{" · "}
          {w(check.result.matches ? "matched" : "mismatch")}.{" "}
          {w("chainAmount")} {check.result.chain_amount} · {w("ledgerAmount")} {check.result.ledger_amount}
        </div>}
        <Table columns={[t("账户邮箱", "Account email"), w("address"), w("tx"), w("status"), w("ledgerAmount"), w("recheck")]}
          rows={data.items.map(row => ({
            key: row.user_id + ":" + row.tx_id, cells: [
              row.email, <code className="nile-break">{row.address}</code>,
              <a href={"https://nile.tronscan.org/#/transaction/" + row.tx_id} target="_blank" rel="noreferrer">
                <code>{row.tx_id.slice(0, 12)}…</code>
              </a>,
              w(row.state), row.amount,
              <button className="outline" disabled={busy} onClick={() => void reconcile(row)}>{w("recheck")}</button>,
            ],
          }))} />
        <div className="ledger-nav">
          <button className="outline" disabled={busy || pagesSeen.length < 2}
            onClick={() => { setCheck(undefined); setPagesSeen(pagesSeen.slice(0, -1)); }}>{t("上一页", "Previous")}</button>
          <button className="outline" disabled={busy || data.next == null} onClick={() => {
            if (data.next != null) { setCheck(undefined); setPagesSeen([...pagesSeen, data.next]); }
          }}>{t("下一页", "Next")}</button>
        </div>
      </section>}
  </>;
}

export default function NileReconciliation() {
  const [params] = useSearchParams();
  const t = useT(), w = nileText(t);
  const withdrawals = params.get("view") === "withdrawals";
  return <Protected>{({ user }) => user.is_admin ? <div className="wallet operator-console">
    <div className="page-top">
      <h1>{w(withdrawals ? "withdrawTitle" : "admin")}</h1>
      <Link className="outline" to={pages.admin}>{t("返回管理后台", "Back to administration")}</Link>
    </div>
    <nav className="nile-admin-tabs">
      <Link className="outline" aria-current={!withdrawals ? "page" : undefined} to={pages.adminNile}>{w("admin")}</Link>
      <Link className="outline" aria-current={withdrawals ? "page" : undefined}
        to={pages.adminNile + "?view=withdrawals"}>{w("withdrawTitle")}</Link>
    </nav>
    {withdrawals ? <NileWithdrawalQueue key={user.id} owner={user.id} /> : <ReportPage key={user.id} owner={user.id} />}
  </div> : <Navigate to={pages.account} replace />}</Protected>;
}
