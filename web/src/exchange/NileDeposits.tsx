import { useContext, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { errorCode, localError, useT } from "./language";
import { fundingText } from "./locales/funding";
import { nileText } from "./locales/nile";
import { pages } from "./routes";
import { SupportChatContext } from "./supportChatContext";
import { Loading } from "./ui";

export type ClaimState = "pending" | "failed" | "unmatched" | "credited";
export type NileClaim = { tx_id: string; state: ClaimState; amount: string; updated_at: number };
type Overview = { enabled: false } | {
  enabled: true; contract: string; address: string | null; balance: string; eligible: boolean; items: NileClaim[];
};

const endpoint = "/exchange/funding/nile";

export function DepositSupportLink({ portuguese }: { portuguese: boolean }) {
  const t = useT(), f = fundingText(t, portuguese);
  const openSupport = useContext(SupportChatContext);
  return openSupport ? <button className="primary" type="button" onClick={event => openSupport(event.currentTarget)}>
    {f("contactDepositSupport")}
  </button> : <Link className="primary" to={pages.support + "?chat=deposit"}>{f("contactDepositSupport")}</Link>;
}

export function NileDeposits({ owner, portuguese }: { owner: string; portuguese: boolean }) {
  const t = useT(), w = nileText(t, portuguese);
  const cache = useQueryClient();
  const queryKey = ["exchange", "funding", "nile", owner];
  const overview = useQuery({
    queryKey, retry: false,
    queryFn: async ({ signal }) => (await api.get<Overview>(endpoint, { signal })).data,
  });
  const [txId, setTxId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [outcome, setOutcome] = useState<ClaimState>();
  const [copied, setCopied] = useState(false);
  const data = overview.data;

  async function act(path: "/address" | "/claims", hash?: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    setOutcome(undefined);
    try {
      if (path === "/claims") {
        const result = await api.post<NileClaim>(endpoint + path, { tx_id: hash }, { timeout: 12000 });
        setOutcome(result.data.state);
      } else await api.post(endpoint + path, undefined, { timeout: 12000 });
      await cache.invalidateQueries({ queryKey });
    } catch (err) {
      const code = errorCode(err);
      setError(code === "nile_disabled" || code === "nile_identity_required" || code === "nile_pool_empty"
        || code === "nile_address_required" || code === "nile_claim_limit" || code === "tron_unavailable"
        ? w(code) : localError(err, t));
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const hash = txId.trim();
    if (/^[0-9a-fA-F]{64}$/.test(hash)) void act("/claims", hash);
  }

  if (!data) return <Loading retry={overview.isError ? overview.refetch : undefined} />;
  if (!data.enabled) return <div><DepositSupportLink portuguese={portuguese} /></div>;
  return <div className="nile-deposit" aria-busy={busy}>
    <h3>{w("title")}</h3>
    <div className="funding-notice"><p>{w("testOnly")}</p></div>
    {!data.eligible ? <p>{w("locked")}</p> : !data.address ?
      <button className="primary" disabled={busy} onClick={() => void act("/address")}>{w("create")}</button> : <>
      <dl className="nile-addresses">
        <div><dt>{w("address")}</dt><dd><code>{data.address}</code>
          <button className="outline" onClick={async () => {
            try { await navigator.clipboard.writeText(data.address!); setCopied(true); }
            catch { setCopied(false); }
          }}>{w(copied ? "copied" : "copy")}</button>
        </dd></div>
        <div><dt>{w("contract")}</dt><dd><code>{data.contract}</code></dd></div>
        <div><dt>{w("balance")}</dt><dd><strong>{data.balance}</strong></dd></div>
      </dl>
      <form onSubmit={submit} className="nile-check">
        <label>{w("tx")}<input value={txId} onChange={event => {
          setTxId(event.target.value); setOutcome(undefined); setError("");
        }} disabled={busy} maxLength={64} pattern="[0-9a-fA-F]{64}" required autoComplete="off" spellCheck={false} /></label>
        <button className="primary" disabled={busy}>{w("check")}</button>
      </form>
    </>}
    {outcome && <p role="status">{w(outcome)}</p>}
    {error && <p role="alert" className="down">{error}</p>}
    <section className="nile-history">
      <h3>{w("history")}</h3>
      {data.items.length ? <ul>{data.items.map(item => <li key={item.tx_id}>
        <a href={"https://nile.tronscan.org/#/transaction/" + item.tx_id} target="_blank" rel="noreferrer">
          <code>{item.tx_id.slice(0, 12)}…{item.tx_id.slice(-6)}</code>
        </a>
        <span>{w(item.state)}</span>
        {item.state === "credited" ? <b>{item.amount}</b> : data.eligible &&
          <button className="outline" disabled={busy} onClick={() => void act("/claims", item.tx_id)}>{w("recheck")}</button>}
      </li>)}</ul> : <p>{w("empty")}</p>}
    </section>
  </div>;
}
