import { useSyncExternalStore } from "react";
import { mobileText } from "./locales/mobile";
import type { Translate } from "./language";
import { devicePrefix } from "./ownerStorage";

declare global {
  interface Window {
    fdPaperDelivery?: ReceiptBridge;
    fdPaperDevice?: { postMessage: (command: "notify") => void };
  }
}

// Preferences and an opaque cursor only. Device permissions never grant access to trading.
type Preference = "swipe" | "notifications";
const changed = "fd-device-change";
const key = (owner: string, kind: Preference) => devicePrefix(owner) + kind;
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

type ReceiptBridge = {
  postMessage: (command: string) => void;
  onmessage: ((event: MessageEvent) => void) | null;
};
export type DeliveryState = "posted" | "muted" | "retry" | "legacy";
type Delivery = { id?: number; valid: () => boolean };

// Android can acknowledge a post without receiving any account or message ID.
// The random challenge also keeps a late reply from completing the next attempt.
const waiting = new WeakSet<ReceiptBridge>();
function postNative(bridge: ReceiptBridge): Promise<DeliveryState> {
  if (waiting.has(bridge)) return Promise.resolve("retry");
  const nonce = crypto.randomUUID().replace(/-/g, "");
  return new Promise(resolve => {
    let done = false;
    const timeout = window.setTimeout(() => finish("retry"), 1500);
    function finish(state: DeliveryState) {
      if (done) return;
      done = true;
      window.clearTimeout(timeout);
      waiting.delete(bridge);
      resolve(state);
      bridge.onmessage = null;
    }
    waiting.add(bridge);
    try {
      bridge.onmessage = event => {
        for (const result of ["posted", "muted", "retry"] as const) {
          if (event.data === result + ":" + nonce) return finish(result);
        }
      };
      bridge.postMessage("notify:" + nonce);
    } catch { finish("retry"); }
  });
}

export async function notifyDevice(owner: string, t: Translate, delivery?: Delivery): Promise<DeliveryState> {
  try {
    const native = window.fdPaperDelivery;
    const legacy = window.fdPaperDevice;
    const permitted = () => enabled(owner, "notifications") && window.Notification?.permission === "granted";
    if (!native && !legacy && !permitted()) return "muted";
    // Do not serialize permission prompts or service worker lookup behind an arrival.
    const registration = native || legacy ? undefined : await navigator.serviceWorker?.getRegistration();
    const cursor = devicePrefix(owner) + "notified";
    const id = delivery?.id;
    const send = async (): Promise<DeliveryState> => {
      if (delivery && !delivery.valid()) return "muted";
      if (id !== undefined && Number(localStorage.getItem(cursor)) >= id) return "muted";
      let state: DeliveryState = "posted";
      if (native) state = await postNative(native);
      else if (legacy) {
        legacy.postMessage("notify");
        state = "legacy";
      } else {
        if (!permitted()) return "muted";
        if (!registration?.active) return "retry";
        await registration.showNotification("FD Paper", {
          body: mobileText(t)("notification"), icon: "/fd-paper-192.png",
          tag: "fd-paper-inbox", silent: true,
        });
      }
      // Nothing is marked delivered on failure. A failed cursor write after
      // a successful post must not cause another notification in this tab.
      if (id !== undefined && (state === "posted" || state === "legacy")) {
        try {
          if (Number(localStorage.getItem(cursor)) < id) localStorage.setItem(cursor, String(id));
        } catch { /* The session still suppresses repeats for this arrival. */ }
      }
      return state;
    };
    if (id !== undefined && navigator.locks) return await navigator.locks.request(cursor, send);
    return await send();
  } catch { return "retry"; }
}
