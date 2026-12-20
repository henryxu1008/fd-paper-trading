import { connectionText } from "./locales/connections";
import { useT } from "./language";
import { utc } from "./format";
import type { StreamStatus } from "./connectionOrders";
import "./venueStream.css";

export function VenueStream({ stream }: { stream?: StreamStatus | null }) {
  const w = connectionText(useT());
  if (!stream) return null;
  const live = stream.phase === "live";
  return <div className="venue-stream">
    <strong className={live ? "up" : "gold"} role="status">
      <span aria-hidden="true" />{w("stream")} · {w(stream.phase)}
    </strong>
    <span>{w("lastVerified")} {stream.synced_at ? utc(stream.synced_at, true) + " UTC" : "—"}</span>
    <span>{w("events")} {stream.updates ?? 0} · {w("reconnects")} {stream.reconnects ?? 0}</span>
    {stream.last_event && <span>{w("lastEvent")} {utc(stream.last_event, true)} UTC</span>}
  </div>;
}
