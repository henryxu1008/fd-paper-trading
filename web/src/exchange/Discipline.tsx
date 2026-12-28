import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { IconClockPause, IconPencil, IconRefresh, IconShieldCheck } from "@tabler/icons-react";
import { isAxiosError } from "axios";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../store/auth";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { Protected } from "./Wallet";
import { Loading } from "./ui";
import { amount, signed, tone, utc } from "./format";
import { localError, useT } from "./language";
import { disciplineText } from "./locales/discipline";
import { disciplineKey, endpoint, parseLimits, periods, useDiscipline, type DisciplineState } from "./disciplineState";
import type { Portfolio } from "./types";
import "./discipline.css";

type User = Portfolio["user"];
const time = (stamp: number) => utc(stamp, true) + " UTC";
const durationLabels = ["minutes", "hour", "four", "day"] as const;
type Operation = { snapshot: DisciplineState; kind: "edit" | "start" };

function Change({ user, operation, close, saved }: {
  user: User; operation: Operation; close: () => void; saved: () => void;
}) {
  const t = useT(), w = disciplineText(t);
  const cache = useQueryClient();
  const { snapshot, kind } = operation;
  const limits = kind === "edit";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || reload) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const values = limits ? parseLimits(String(data.get("orders")), String(data.get("loss")))
      : { minutes: Number(data.get("minutes")) };
    if (!values) return setError(w("invalid"));
    const body = { version: snapshot.version, current_password: data.get("current_password"), ...values };
    (form.elements.namedItem("current_password") as HTMLInputElement).value = "";
    const token = useAuth.getState().token;
    const queryKey = disciplineKey(user.id);
    setError("");
    setBusy(true);
    try {
      // Never cache the password. The version captured on open prevents stale
      // forms from overwriting edits or starting a second cooling-off period.
      const result = await api.request<DisciplineState>({
        method: limits ? "PUT" : "POST", url: limits ? endpoint : endpoint + "/cooldown", data: body, timeout: 12000,
      });
      await cache.cancelQueries({ queryKey });
      if (token !== useAuth.getState().token) return;
      cache.setQueryData<DisciplineState>(queryKey, old =>
        old && old.version > result.data.version ? old : result.data);
      saved();
    } catch (err) {
      const status = isAxiosError(err) ? err.response?.status : undefined;
      const unknown = !status || status >= 500;
      if (unknown || status === 409) {
        setReload(true);
        void cache.invalidateQueries({ queryKey });
      }
      setError(unknown ? w("pending") : localError(err, t));
    } finally { setBusy(false); }
  }

  return <Dialog title={w(kind)} close={close} busy={busy}>
    <form className="money-form credential-form" onSubmit={submit}>
      {limits ? <>
        <label>{w("maxOrders")}
          <input name="orders" inputMode="numeric" autoComplete="off" maxLength={4}
            placeholder={w("unlimited")} defaultValue={snapshot.max_orders ?? ""} />
        </label>
        <label>{w("maxLoss")} (USDT)
          <input name="loss" inputMode="decimal" autoComplete="off" maxLength={13}
            placeholder={w("unlimited")} defaultValue={snapshot.max_loss ?? ""} />
        </label>
        <p>{w("hint")}</p>
      </> : <>
        <label>{w("duration")}<select name="minutes" defaultValue={periods[0]}>
          {periods.map((n, i) => <option key={n} value={n}>{w(durationLabels[i])}</option>)}
        </select></label>
        <p className="gold">{w("lock")}</p>
        <p>{w("existing")}</p>
      </>}
      <CurrentPassword email={user.email} />
      {error && <p role="alert" className="down">{error}</p>}
      <button className="primary" disabled={busy || reload}>{w(limits ? "save" : "confirm")}</button>
    </form>
  </Dialog>;
}

function Meter({ label, used, max, unit = "" }: {
  label: string; used: number | null; max: number | null; unit?: string;
}) {
  const w = disciplineText(useT());
  return <div className="quota-meter">
    <span>{label}</span>
    <div><strong>{used === null ? "—" : amount(used)}</strong> / {max === null ? w("unlimited") : amount(max)} {unit}</div>
    {max !== null && used !== null && <progress aria-label={label} className={used >= max ? "reached" : ""}
      max={max} value={Math.min(used, max)} />}
  </div>;
}

function Dashboard({ user }: { user: User }) {
  const t = useT(), w = disciplineText(t);
  const query = useDiscipline(user.id);
  const [op, setOp] = useState<Operation>();
  const [notice, setNotice] = useState<"done" | "started">();
  const refresh = () => { setNotice(undefined); void query.refetch(); };
  const d = query.data;
  if (!d) return <Loading retry={query.isError || query.isPaused ? refresh : undefined} />;
  const stale = query.isError || query.isPaused;
  const open = (kind: Operation["kind"]) => {
    setNotice(undefined);
    setOp({ snapshot: d, kind });
  };
  return <section className="wallet discipline-page">
    <div className="page-top">
      <h1>{w("title")}</h1>
      <div className="wallet-links">
        <Link className="outline" to="/journal">{t("交易日志", "Trading journal")}</Link>
        <Link className="outline" to="/orders">{t("订单中心", "Order center")}</Link>
        <button className="outline" onClick={refresh} disabled={query.isFetching}>
          <IconRefresh size={16} />{t("刷新", "Refresh")}
        </button>
      </div>
    </div>
    <div className="discipline-banner">
      <strong className={d.blocked.length || stale ? "gold" : "up"}>
        {stale ? w("stale") : w(d.blocked.length ? "blocked" : "open")}
      </strong>
      <span>{w("updated")} · {time(d.now)}</span>
    </div>
    {notice && <p role="status" className="up">{w(notice)}</p>}
    {d.blocked.length > 0 && <div className="discipline-reasons" role="status">
      {d.blocked.map(code => <strong key={code}>{w(code)}</strong>)}
      <p>{w("existing")}</p>
    </div>}
    <div className="discipline-grid">
      <section className="panel">
        <h2><IconShieldCheck />{w("rules")}</h2>
        <div className="discipline-meters">
          <Meter label={w("count")} used={d.orders} max={d.max_orders} />
          <Meter label={w("loss")} used={d.realized_pnl === null ? null : Math.max(0, -Number(d.realized_pnl))}
            max={d.max_loss === null ? null : Number(d.max_loss)} unit="USDT" />
        </div>
        <dl>
          <div><dt>{w("result")}</dt>{d.realized_pnl === null ? <dd>{w("missing")}</dd> :
            <dd className={tone(d.realized_pnl)}>{signed(d.realized_pnl, 8)} USDT</dd>}</div>
          <div><dt>{w("resets")}</dt><dd>{time(d.day_end)}</dd></div>
        </dl>
        <button className="primary" disabled={stale} onClick={() => open("edit")}>
          <IconPencil size={16} />{w("edit")}
        </button>
      </section>
      <section className="panel">
        <h2><IconClockPause />{w("cool")}</h2>
        <strong className="cool-state">{d.cooldown_until ? w("until") + " · " + time(d.cooldown_until) : w("inactive")}</strong>
        <p>{w("lock")}</p>
        {!d.blocked.length && <p>{w("existing")}</p>}
        <button className="outline" disabled={stale || !!d.cooldown_until} onClick={() => open("start")}>
          {w("start")}
        </button>
      </section>
    </div>
    <section className="discipline-scope"><h2>{w("scope")}</h2><p>{w("countHelp")}</p><p>{w("lossHelp")}</p></section>
    {op && <Change user={user} operation={op} close={() => { setOp(undefined); refresh(); }}
      saved={() => { setNotice(op.kind === "edit" ? "done" : "started"); setOp(undefined); }} />}
  </section>;
}

export default function Discipline() {
  return <Protected>{wallet => <Dashboard key={wallet.user.id} user={wallet.user} />}</Protected>;
}
