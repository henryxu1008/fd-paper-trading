import { useSyncExternalStore } from "react";
import { mobileText } from "./locales/mobile";
import type { Translate } from "./language";

declare global {
  interface Window {
    fdPaperDevice?: { postMessage: (command: "notify") => void };
  }
}

// Store only preferences. Device permissions never grant access to trading.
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

export async function notifyDevice(owner: string, t: Translate) {
  try {
    // The Android shell owns opt-in, system permission and redaction. Only
    // a fixed signal crosses that bridge, never inbox or account contents.
    if (window.fdPaperDevice) {
      window.fdPaperDevice.postMessage("notify");
      return;
    }
    if (!enabled(owner, "notifications") || window.Notification?.permission !== "granted") return;
    const registration = await navigator.serviceWorker?.getRegistration();
    if (!registration?.active || !enabled(owner, "notifications")) return;
    await registration.showNotification("FD Paper", {
      body: mobileText(t)("notification"), icon: "/fd-paper-192.png",
      tag: "fd-paper-inbox", silent: true,
    });
  } catch { /* An unavailable notification channel never interrupts the in-app inbox. */ }
}
