import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";
import { IconDownload, IconRefresh, IconShieldLock } from "@tabler/icons-react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { FactorInput, useLoginFactor } from "../components/FactorInput";
import { useAuth } from "../store/auth";
import { downloadBlob } from "./CsvButton";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { errorCode, localError, useT } from "./language";
import { privacyText } from "./locales/privacy";
import { realFundingText } from "./locales/realFunding";
import { forgetClosedAccount } from "./ownerStorage";
import { pages } from "./routes";

type Policy = { user_id: string; retention_days: number; blockers: string[]; factor_required: boolean };
type Action = "export" | "close";
type Account = { id: string; email: string };
type Notice = "ready" | "privacy_blocked" | "uncertain";

export const privacyKey = (owner: string) => ["exchange", "portfolio", "privacy", owner] as const;
const endpoint = "/exchange/privacy";

// Axios delivers error envelopes as blobs too. Decode small errors only,
// leaving the streamed archive (and its exact numeric values) untouched.
async function privacyError(error: unknown) {
  const blob = isAxiosError(error) ? error.response?.data : null;
  if (!(blob instanceof Blob) || blob.size > 16384) return error;
  try {
    return { response: { data: JSON.parse(await blob.text()) } };
  } catch { return error; }
}

async function readPolicy(id: string, signal: AbortSignal) {
  const { data } = await api.get<Policy>(endpoint, { signal, timeout: 10000 });
  if (!id || data?.user_id !== id || !Number.isSafeInteger(data.retention_days) || data.retention_days < 0 ||
      typeof data.factor_required !== "boolean" || !Array.isArray(data.blockers) ||
      data.blockers.some(item => typeof item !== "string")) throw new Error("Invalid privacy state");
  return data;
}

function Requirements({ blockers }: { blockers: string[] }) {
  const t = useT();
  const w = privacyText(t);
  return <div className="privacy-requirements" id="closure-requirements">
    <h3>{w("blocked")}</h3>
    {blockers.map(blocker => {
      switch (blocker) {
        case "staff_role": return <div key={blocker}>
          <span>{w("staff")}</span><Link to={pages.support}>{t("在线客服", "Support")}</Link>
        </div>;
        case "real_funds": return <div key={blocker}>
          <span>{realFundingText(t)("walletFunds")}</span>
          <Link to={pages.funding}>{t("资金中心", "Funding center")}</Link>
        </div>;
        case "active_orders": return <div key={blocker}>
          <span>{w("orders")}</span>
          <Link to={pages.wallet + "?tab=orders"}>{t("当前委托", "Open orders")}</Link>
          <Link to={pages.wallet + "?tab=futures"}>{t("合约持仓", "Perpetuals")}</Link>
          <Link to={pages.wallet + "?tab=options"}>{t("期权持仓", "Options")}</Link>
        </div>;
        case "active_plans": return <div key={blocker}>
          <span>{w("plans")}</span>
          <Link to={pages.leaders + "?tab=mine"}>{t("我的跟单", "Following")}</Link>
          <Link to={pages.strategies + "?tab=mine"}>{t("我的策略", "My strategies")}</Link>
          <Link to={pages.bots + "?tab=mine"}>{t("我的机器人", "My bots")}</Link>
        </div>;
        default: return <div key={blocker}>
          <span>{w(blocker === "not_invited" ? "invite" : "other")}</span>
          <Link to={pages.support}>{t("在线客服", "Support")}</Link>
        </div>;
      }
    })}
  </div>;
}

function PrivacyDialog({ id, email, action, required, dismiss }: Account & {
  action: Action; required: boolean; dismiss: (status?: Notice) => void;
}) {
  const t = useT();
  const w = privacyText(t);
  const closing = action === "close";
  const [verify, setVerify] = useState(!closing);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const factor = useLoginFactor(required);
  const token = useAuth(state => state.token);
  const cache = useQueryClient();
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!verify || request.current || !token || token !== useAuth.getState().token) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const confirm_email = String(fields.get("confirm_email")).trim().toLowerCase();
    if (closing && confirm_email !== email.toLowerCase()) return setError(w("privacy_email_mismatch"));
    const body = { current_password: fields.get("current_password"), ...factor.fields(), ...(closing && { confirm_email }) };
    form.reset();
    const controller = new AbortController();
    request.current = controller;
    const current = () => !controller.signal.aborted && token === useAuth.getState().token;
    setBusy(true);
    setError("");
    try {
      // Never put credentials or the archive in a query, mutation or offline retry queue.
      const { data, status, headers } = await api.post(endpoint + "/" + action, body, {
        signal: controller.signal, timeout: closing ? 20000 : 60000, responseType: closing ? "json" : "blob",
      });
      if (!current()) return;
      if (closing) {
        if (status !== 204) return dismiss("uncertain");
        forgetClosedAccount(id);
        // Protected owns the login redirect after the session tree remounts.
        useAuth.getState().logout("closed");
        cache.clear();
      } else {
        if (headers["x-export-owner"] !== id || !(data instanceof Blob) || !data.size ||
            data.type.split(";")[0] !== "application/json") throw new Error("Unexpected personal archive");
        downloadBlob(data, "personal-data.json");
        dismiss("ready");
      }
    } catch (error) {
      const err = await privacyError(error);
      if (!current()) return;
      const code = errorCode(err);
      if (code === "privacy_blocked") return dismiss("privacy_blocked");
      const status = isAxiosError(error) ? error.response?.status : undefined;
      if (closing && (!code || status === 408 || (status && status >= 500))) return dismiss("uncertain");
      factor.requested(err);
      setError(localError(err, t));
    } finally {
      request.current = undefined;
      setBusy(false);
    }
  }

  return <Dialog title={w(action)} close={() => dismiss()} busy={busy}>
    {!verify ? <div className="money-form credential-form">
      <strong>{w("before")}</strong>
      <p>{w("impact")}</p><p>{w("removal")}</p><p>{w("kept")}</p>
      <button className="outline" type="button" onClick={() => setVerify(true)}>{w("continue")}</button>
      <button className="text-action" type="button" onClick={() => dismiss()}>{t("取消", "Cancel")}</button>
    </div> : <form className="money-form credential-form" onSubmit={submit}>
      {closing ? <>
        <p>{w("impact")}</p>
        <label>{w("email")}
          <input type="email" name="confirm_email" autoComplete="off" required maxLength={320} autoFocus />
        </label>
      </> : <><p>{w("contents")}</p><p>{w("sensitive")}</p></>}
      <CurrentPassword email={email} />
      <FactorInput factor={factor} label={t("动态验证码或备用码", "Authenticator or backup code")} autoFocus={false} />
      {error && <div role="alert" className="down">{error}</div>}
      <button className={closing ? "outline down" : "primary"} disabled={busy}>
        {busy ? t("处理中…", "Working…") : w(closing ? "confirm" : "download")}
      </button>
    </form>}
  </Dialog>;
}

export function PrivacyPanel({ id, email, onExport }: Account & { onExport: () => void }) {
  const t = useT();
  const w = privacyText(t);
  const { hash } = useLocation();
  const panel = useRef<HTMLElement>(null);
  const [action, setAction] = useState<Action>();
  const [result, setResult] = useState<Notice>();
  const policy = useQuery({
    queryKey: privacyKey(id), queryFn: ({ signal }) => readPolicy(id, signal),
    enabled: !action, retry: false, gcTime: 0,
  });
  const { data, isError, isFetching } = policy;
  useEffect(() => {
    if (hash === "#privacy") panel.current?.scrollIntoView?.({ block: "start" });
  }, [hash]);
  return <section className="panel privacy-panel" id="privacy" aria-labelledby="privacy-title" ref={panel}>
    <div className="page-top">
      <h2 id="privacy-title"><IconShieldLock />{w("title")}</h2>
      <button className="outline" disabled={isFetching} onClick={() => { setResult(undefined); void policy.refetch(); }}>
        <IconRefresh size={16} />{w("refresh")}
      </button>
    </div>
    {isError && <p role="alert" className="down">{localError(policy.error, t)}</p>}
    {data && <>
      <p>{w("retention").replace("{days}", String(data.retention_days))}</p>
      <p>{w("removal")} {w("kept")}</p>
      {!!data.blockers.length && <Requirements blockers={data.blockers} />}
      {result && <p role={result === "ready" ? "status" : "alert"} className={result === "ready" ? "up" : "down"}>{w(result)}</p>}
      <div className="privacy-actions">
        <button className="outline" onClick={() => setAction("export")} disabled={isError || isFetching}>
          <IconDownload size={16} />{w("export")}
        </button>
        <button className="outline down" onClick={() => setAction("close")}
          aria-describedby={data.blockers.length ? "closure-requirements" : undefined}
          disabled={isError || isFetching || !!data.blockers.length}>{w("close")}</button>
      </div>
      {action && <PrivacyDialog id={id} email={email} required={data.factor_required} action={action}
        dismiss={status => {
          setAction(undefined);
          setResult(status);
          if (status === "ready") onExport();
        }} />}
    </>}
  </section>;
}
