import { useEffect, useMemo, useSyncExternalStore } from "react";
import type { Action, Result } from "./types";

export function validResult(value: Result | null | undefined): value is Result {
  return !!value && (value.sequence === undefined || (Number.isSafeInteger(value.sequence) && value.sequence > 0)) &&
    typeof value.id === "string" && !!value.id.trim() &&
    typeof value.event === "string" && !!value.event.trim() && typeof value.replayed === "boolean";
}

// A receipt selector must survive a reload but must never be sufficient to
// re-issue an operation. Keep the body, quote and credentials out of storage.
export type Receipt = { owner: string; request_id: string; kind: Action["action"] };
const key = (owner: string) => "fd-exchange-pending-v2:" + owner;
const legacy = (owner: string) => "fd-exchange-pending-v1" + owner;
const changed = "fd-exchange-command";
const notify = () => window.dispatchEvent(new Event(changed));
export const idPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export type Lookup = { owner_id: string; request_id: string; result: Result | null; closed?: boolean };

// An empty GET says nothing about commands still in flight. Only the
// authenticated resolver can attest that the server has closed the ID.
export function checkedResult(data: Lookup, owner: string, id: string, requireClosed = false) {
  if (data?.request_id !== id || data.owner_id !== owner || (requireClosed && data.closed !== true) ||
      (data.result !== null && (!validResult(data.result) || !data.result.replayed)))
    throw new Error("Receipt mismatch");
  return data.result;
}
const kinds: Action["action"][] = ["place", "replace", "close", "cancel", "protect", "margin", "asset", "copy_start",
  "copy_control", "strategy_start", "strategy_publish", "strategy_unpublish", "strategy_portfolio", "trader_copy", "bot_start"];

function parse(owner: string, value: string | null): Receipt | null {
  if (!value) return null;
  try {
    const row = JSON.parse(value);
    const kind = row?.kind ?? row?.action?.action;
    if (row?.owner === owner && typeof row.request_id === "string" && idPattern.test(row.request_id) && kinds.includes(kind))
      return { owner, request_id: row.request_id.toLowerCase(), kind };
  } catch { /* Corrupt storage cannot create a command. */ }
  return null;
}

function subscribe(update: () => void) {
  window.addEventListener("storage", update);
  window.addEventListener(changed, update);
  window.addEventListener("pageshow", update);
  return () => {
    window.removeEventListener("storage", update);
    window.removeEventListener(changed, update);
    window.removeEventListener("pageshow", update);
  };
}

function snapshot(owner?: string) {
  try {
    return owner ? localStorage.getItem(key(owner)) ?? sessionStorage.getItem(legacy(owner)) : null;
  } catch { return null; }
}

export function canCoordinate() {
  try { return typeof navigator.locks?.request === "function"; } catch { return false; }
}

// localStorage alone cannot atomically reserve a slot. Do not queue a click
// behind another tab's POST or run a mutation without the account lock.
export async function exclusive(owner: string, work: () => Promise<boolean>) {
  if (!canCoordinate()) return false;
  return navigator.locks.request(key(owner), { ifAvailable: true }, lock => lock ? work() : false);
}

export function useReceipt(owner?: string) {
  const raw = useSyncExternalStore(subscribe, () => snapshot(owner));
  const current = useMemo(() => owner ? parse(owner, raw) : null, [owner, raw]);
  useEffect(() => {
    if (!owner) return;
    // Another tab may already be recovering a different old request. Strip
    // this one down now, then promote it as soon as the shared slot is free.
    try {
      const old = parse(owner, sessionStorage.getItem(legacy(owner)));
      if (!old) return;
      sessionStorage.setItem(legacy(owner), JSON.stringify(old));
      void exclusive(owner, async () => {
        if (parse(owner, sessionStorage.getItem(legacy(owner)))?.request_id !== old.request_id) return false;
        const shared = parse(owner, localStorage.getItem(key(owner)));
        if (shared && shared.request_id !== old.request_id) return false;
        if (!shared) localStorage.setItem(key(owner), JSON.stringify(old));
        sessionStorage.removeItem(legacy(owner));
        notify();
        return true;
      }).catch(() => { /* The old selector remains recoverable in this tab. */ });
    } catch { /* Keep the legacy record until migration succeeds. */ }
  }, [owner, raw]);
  return current;
}

export function reserve(receipt: Receipt) {
  const { owner, request_id } = receipt;
  if (parse(owner, localStorage.getItem(key(owner))) || parse(owner, sessionStorage.getItem(legacy(owner)))) {
    notify();
    return false;
  }
  localStorage.setItem(key(owner), JSON.stringify(receipt));
  notify();
  return parse(owner, localStorage.getItem(key(owner)))?.request_id === request_id;
}

export function isCurrent({ owner, request_id }: Receipt) {
  return parse(owner, snapshot(owner))?.request_id === request_id;
}

// An old GET or POST can finish after another tab has already advanced.
export function release({ owner, request_id }: Receipt) {
  if (parse(owner, localStorage.getItem(key(owner)))?.request_id === request_id)
    localStorage.removeItem(key(owner));
  if (parse(owner, sessionStorage.getItem(legacy(owner)))?.request_id === request_id)
    sessionStorage.removeItem(legacy(owner));
  notify();
}
