import { useState, type FormEvent } from "react";
import { Dialog } from "./Dialog";
import { CurrentPassword } from "./PasswordForm";
import { useT } from "./language";
import { liveText } from "./locales/venues";
import { labels, type DetachedReview } from "./venueModel";
import { time } from "./VenueOverview";

function identity(row: DetachedReview) {
  return [row.venue && labels[row.venue], row.site, row.alias, "#" + row.recovery_id.slice(0, 8)].filter(Boolean).join(" · ");
}

export function DetachedRecovery({ reviews, email, disabled, archive }: {
  reviews: DetachedReview[]; email: string; disabled: boolean;
  archive: (data: Pick<DetachedReview, "recovery_id" | "snapshot_revision"> & {
    reviewed: true; current_password: string;
  }) => void;
}) {
  const w = liveText(useT());
  const [selected, select] = useState<DetachedReview>();
  const [reviewed, review] = useState(false);
  const valid = selected?.can_archive && reviews.some(row => row.recovery_id === selected.recovery_id
    && row.can_archive && row.snapshot_revision === selected.snapshot_revision);
  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !valid || disabled || !reviewed) return;
    const field = event.currentTarget.elements.namedItem("current_password") as HTMLInputElement;
    const current_password = field.value;
    field.value = "";
    select(undefined);
    archive({ current_password, reviewed: true, recovery_id: selected.recovery_id,
      snapshot_revision: selected.snapshot_revision });
  }
  return <section className="panel">
    <h2>{w("detachedTitle")}</h2>
    <p>{w("detachedHelp")}</p>
    {reviews.map(row => <div className="restore-review" key={row.recovery_id}>
      <h3>{identity(row)}</h3>
      <dl className="live-checks">
        <div><dt>{w("detachedBatch")}</dt><dd>{time(row.started_at)} UTC</dd></div>
        <div><dt>{w("detachedSynced")}</dt><dd>{row.synced_at ? time(row.synced_at) + " UTC" : "—"}</dd></div>
        <div><dt>{w("lookupCount")}</dt><dd>{row.pending}</dd></div>
        <div><dt>{w("absentOrders")}</dt><dd>{row.missing_orders}</dd></div>
      </dl>
      {!!row.missing_orders && <p className="down">{w("checkPrevious")}</p>}
      {row.can_archive ? <button className="outline" disabled={disabled} onClick={() => {
        review(false);
        select(row);
      }}>{w("detachedArchive")}</button> : <p className="gold">{w("detachedRebind")}</p>}
    </div>)}
    {selected && <Dialog title={w("detachedArchive")} close={() => select(undefined)}>
      <form className="money-form credential-form live-confirm" onSubmit={confirm}>
        <strong>{identity(selected)}</strong>
        <p>{w("detachedEffect")}</p>
        <label className="restore-consent">
          <input type="checkbox" required checked={reviewed} onChange={e => review(e.target.checked)} />
          {w("detachedConsent")}
        </label>
        <CurrentPassword email={email} />
        {!valid && <p role="alert">{w("changed")}</p>}
        <button className="primary" disabled={disabled || !valid || !reviewed}>
          {w("verify")} · {w("detachedArchive")}
        </button>
      </form>
    </Dialog>}
  </section>;
}
