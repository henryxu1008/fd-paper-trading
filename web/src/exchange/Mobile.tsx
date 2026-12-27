import { useState } from "react";
import { Link } from "react-router-dom";
import { IconArrowUpRight, IconBell, IconDeviceMobile, IconHandMove, IconShieldLock } from "@tabler/icons-react";
import { useDeviceSetting } from "./device";
import { useT } from "./language";
import { mobileText } from "./locales/mobile";
import { Protected } from "./Wallet";
import { NotificationSettings } from "./NotificationSettings";
import type { NotificationPreferences } from "./types";
import "./device.css";

function Settings({ owner, preferences }: { owner: string; preferences?: NotificationPreferences }) {
  const t = useT(), w = mobileText(t);
  const [swipe, setSwipe] = useDeviceSetting(owner, "swipe");
  const [opted, setOpted] = useDeviceSetting(owner, "notifications");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const active = opted && window.Notification?.permission === "granted";
  const supported = window.isSecureContext && window.Notification && navigator.serviceWorker;
  const storageError = t("无法保存设备设置。", "Cannot save device settings.");
  async function toggle() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (active) {
        if (!setOpted(false)) { setError(storageError); return; }
        const sw = await navigator.serviceWorker.getRegistration();
        const shown = await sw?.getNotifications?.({ tag: "fd-paper-inbox" });
        shown?.forEach(n => n.close());
      } else if (await Notification.requestPermission() !== "granted") setError(w("denied"));
      else if (!(await navigator.serviceWorker.getRegistration())?.active) setError(w("noNotification"));
      else if (!setOpted(true)) setError(storageError);
    } catch { setError(w("denied")); }
    finally { setBusy(false); }
  }
  return <section className="wallet device-page">
    <div className="page-top"><h1>{w("mobile")}</h1><Link to="/security" className="outline">
      <IconShieldLock size={17} />{t("安全中心", "Security")}</Link></div>
    <div className="device-grid">
      <section className="panel"><h2><IconHandMove />{w("swipe")}</h2>
        <p>{w("swipeHint")}</p>
        <label><input type="checkbox" checked={swipe} onChange={e =>
          setError(setSwipe(e.target.checked) ? "" : storageError)} />{w("swipeOn")}</label>
        <Link to="/trade/BTCUSDT#order" className="text-action">{t("现货交易", "Spot")}<IconArrowUpRight size={16} /></Link>
      </section>
      <section className="panel"><h2><IconBell />{w("notify")}</h2>
        <p>{w("notifyHint")}</p>
        <small>{w("thisDevice")}</small>
        {window.fdPaperDevice ? <p>{w("native")}</p> : supported ?
          <button disabled={busy} className="outline" onClick={() => void toggle()}>{w(active ? "notifyOff" : "notifyOn")}</button>
          : <p>{w("noNotification")}</p>}
        <Link to="/messages" className="text-action">{t("消息中心", "Messages")}<IconArrowUpRight size={16} /></Link>
      </section>
      {preferences && <NotificationSettings owner={owner} preferences={preferences} />}
      <section className="panel"><h2><IconDeviceMobile />{w("app")}</h2>
        <p>{w("offline")}</p>
        <a href="https://github.com/henryxu1008/fd-paper-trading/blob/main/docs/paper-exchange/mobile.md"
          rel="noreferrer" target="_blank" className="text-action">{w("how")}<IconArrowUpRight size={16} /></a>
      </section>
    </div>
    {error && <p role="alert" className="down">{error}</p>}
  </section>;
}

export default function Mobile() {
  return <Protected>{wallet => <Settings key={wallet.user.id} owner={wallet.user.id}
    preferences={wallet.inbox?.preferences} />}</Protected>;
}
