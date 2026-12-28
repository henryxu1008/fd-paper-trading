import { useEffect, useRef, useState } from "react";
import { useAuth } from "../store/auth";
import { useExchange } from "./data";
import { notifyDevice } from "./device";
import { useT } from "./language";
import type { Arrival } from "./types";

// The toast and the device have separate lifetimes. Only the newest eligible
// unread arrival can be retried, never the history in the first snapshot.
export function useArrival(inboxOpen: boolean) {
  const { portfolio, walletFailed, hidden } = useExchange();
  const visible = !hidden && inboxOpen;
  const t = useT();
  const owner = portfolio?.user.id;
  const { latest_id, arrival, unread } = portfolio?.inbox ?? {};
  const seen = useRef<{ owner: string; id: number }>();
  const queued = useRef<{ id: number; token: string | null; left: number }>();
  const [item, setItem] = useState<Arrival>();
  useEffect(() => {
    const prev = seen.current;
    const same = owner && prev?.owner === owner;
    seen.current = owner && latest_id !== undefined ? { owner, id: Math.max(same ? prev.id : 0, latest_id) } : undefined;
    if (!owner || !same || !arrival || !unread || visible) {
      queued.current = undefined;
      setItem(undefined);
      return;
    }
    if (arrival.id > prev.id) {
      setItem(arrival);
      queued.current = { id: arrival.id, token: useAuth.getState().token, left: 3 };
    } else if (arrival.id !== queued.current?.id) queued.current = undefined;
  }, [owner, latest_id, arrival, unread, visible]);
  const id = arrival?.id;
  const held = walletFailed || Boolean(hidden && window.fdPaperDevice);
  useEffect(() => {
    const task = queued.current;
    if (!owner || !task || task.id !== id || !unread || visible || held) return;
    let inactive = false;
    let timer: number | undefined;
    const valid = () => !inactive && queued.current === task && !!task.token && task.token === useAuth.getState().token;
    const deliver = async () => {
      if (!valid() || !task.left) return;
      task.left--;
      const result = await notifyDevice(owner, t, { id, valid });
      if (result !== "retry" || !task.left) {
        if (task === queued.current && !inactive) queued.current = undefined;
      } else if (valid()) {
        // Android can coalesce visible alerts for five seconds.
        timer = window.setTimeout(deliver, task.left === 2 ? 600 : window.fdPaperDelivery ? 5000 : 1800);
      }
    };
    void deliver();
    return () => { inactive = true; window.clearTimeout(timer); };
  }, [owner, id, unread, held, visible, t]);
  // A background frame can be stale by the time the wallet is refreshed.
  // Start the full on-screen lifetime only when the reminder is confirmed.
  const active = item?.kind && owner && seen.current?.owner === owner && item.id === id &&
    !!unread && !visible && !hidden && !walletFailed;
  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => setItem(undefined), 5200);
    return () => window.clearTimeout(timer);
  }, [active, item]);
  return { item: active ? item : undefined, dismiss: () => setItem(undefined) };
}
