import { useSyncExternalStore } from "react";
import { mobileText } from "./locales/mobile";
import type { Translate } from "./language";

declare global {
  interface Window {
    fdPaperDevice?: { postMessage: (command: "notify") => void };
  }
}

// Preferences and an opaque cursor only. Device permissions never grant access to trading.
type Preference = "swipe" | "notifications";
const changed = "fd-device-change";
const key = (owner: string, kind: Preference) => "fd-practice:" + owner + ":" + kind;
function enabled(owner: string, kind: Preference) {
  try { return localStorage.getItem(key(owner, kind)) === "1"; } catch { return false; }
}
function observe(update: () => void) {
  window.addEventListener(changed, update);
  window.addEventListener("storage", update);
  return () => {
    window.removeEventListener(changed, update);
    window.removeEventListener("storage", update);
  };
}

export function useDeviceSetting(owner: string, kind: Preference) {
  const value = useSyncExternalStore(observe, () => enabled(owner, kind));
  function set(next: boolean) {
    try {
      if (next) localStorage.setItem(key(owner, kind), "1");
      else localStorage.removeItem(key(owner, kind));
      window.dispatchEvent(new Event(changed));
      return true;
    } catch { return false; }
  }
  return [value, set] as const;
}

type Delivery = { id: number; valid: () => boolean };

export async function notifyDevice(owner: string, t: Translate, delivery?: Delivery) {
  try {
    // Never hold a cross-tab lock while waiting for a worker or permission.
    const bridge = window.fdPaperDevice;
    const permitted = () => enabled(owner, "notifications") && window.Notification?.permission === "granted";
    if (!bridge && !permitted()) return;
    const registration = bridge ? undefined : await navigator.serviceWorker?.getRegistration();
    const cursor = "fd-practice:" + owner + ":notified";
    const send = () => {
      if (!bridge && (!registration?.active || !permitted())) return;
      if (delivery) {
        if (!delivery.valid() || Number(localStorage.getItem(cursor)) >= delivery.id) return;
        localStorage.setItem(cursor, String(delivery.id));
      }
      // Only the fixed signal crosses the native permission gate.
      if (bridge) return bridge.postMessage("notify");
      return registration?.showNotification("FD Paper", {
        body: mobileText(t)("notification"), icon: "/fd-paper-192.png",
        tag: "fd-paper-inbox", silent: true,
      });
    };
    if (delivery && navigator.locks) await navigator.locks.request(cursor, send);
    else await send();
  } catch { /* An unavailable notification channel never interrupts the in-app inbox. */ }
}
