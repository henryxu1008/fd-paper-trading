import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { IconArrowUpRight, IconBell, IconDeviceMobile, IconHandMove, IconShieldLock } from "@tabler/icons-react";
import { clearDeviceNotifications, notifyDevice, useDeviceSetting, useNotificationPermission, type DeliveryState } from "./device";
import { InstallButton } from "./Install";
import { useInstall } from "./installState";
import { useTrial } from "./TrialProvider";
import { useExchange } from "./data";
import { useAuth } from "../store/auth";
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
  const [result, setResult] = useState<DeliveryState>();
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const { offline, walletFailed, marketFailed, refresh } = useExchange();
  const local = useTrial() === false;
  const worker = useInstall(state => state.worker);
  const permission = useNotificationPermission();
  const active = opted && permission === "granted";
  const supported = window.isSecureContext && window.Notification && navigator.serviceWorker;
  const storageError = t("无法保存设备设置。", "Cannot save device settings.");
  async function testDelivery() {
    if (busy) return;
    const token = useAuth.getState().token;
    setResult(undefined);
    setBusy(true);
    setError("");
    const valid = () => mounted.current && !!token && useAuth.getState().token === token;
    const sent = await notifyDevice(owner, t, { valid });
    if (valid()) { setResult(sent); setBusy(false); }
  }
  async function toggle() {
    if (busy) return;
    const token = useAuth.getState().token;
    setResult(undefined);
    setBusy(true);
    setError("");
    try {
      if (opted) {
        if (!setOpted(false)) { setError(storageError); return; }
        await clearDeviceNotifications();
      } else if (await Notification.requestPermission() !== "granted") setError(w("denied"));
      else if (!(await navigator.serviceWorker.getRegistration())?.active) setError(w("noNotification"));
      else if (mounted.current && token && token === useAuth.getState().token && !setOpted(true)) setError(storageError);
    } catch { setError(w("denied")); }
    finally { setBusy(false); }
  }
  return <section className="wallet device-page">
    <div className="page-top"><h1>{w("mobile")}</h1><Link to="/security" className="outline">
      <IconShieldLock size={17} />{t("安全中心", "Security")}</Link></div>
    <div className="device-grid">
      <section className="panel"><h2><IconDeviceMobile />{t("安装与连接", "Installation and connection")}</h2>
        <strong className={offline || walletFailed || marketFailed ? "gold" : "up"} role="status">
          {offline ? t("已离线，暂停提交", "Offline · Submissions paused") :
            walletFailed || marketFailed ? t("正在同步行情和账户", "Syncing quotes and account") :
              t("行情和账户已连接", "Quotes and account connected")}
        </strong>
        <p>{w("offline")}</p>
        {!window.fdPaperDevice && <>
          <InstallButton />
          <small>{worker === "ready" ? t("断网提示页已就绪，不缓存订单或账户数据。", "Offline notice ready. Orders and account data are never cached.") :
            worker === "checking" ? t("正在准备断网提示页", "Preparing the offline notice") :
              t("当前浏览器无法启用断网提示页，恢复网络后请刷新。", "Offline notice unavailable in this browser. Refresh once reconnected.")}</small>
        </>}
        <button className="outline" type="button" onClick={refresh} disabled={offline}>
          {t("重新同步", "Refresh data")}
        </button>
      </section>
      <section className="panel"><h2><IconHandMove />{w("swipe")}</h2>
        <p>{w("swipeHint")}</p>
        <label><input type="checkbox" checked={swipe} onChange={e =>
          setError(setSwipe(e.target.checked) ? "" : storageError)} />{w("swipeOn")}</label>
        <Link to="/quick" className="text-action">{t("快捷交易", "Quick trade")}<IconArrowUpRight size={16} /></Link>
        <Link to="/trade/BTCUSDT#order" className="text-action">{t("现货交易", "Spot")}<IconArrowUpRight size={16} /></Link>
      </section>
      <section className="panel" aria-label={w("notify")}><h2><IconBell />{w("notify")}</h2>
        <p>{w("notifyHint")}</p>
        <small>{w(window.fdPaperDevice ? "appScope" : "thisDevice")}</small>
        {window.fdPaperDevice ? <p>{w("native")}</p> : supported ? <>
          {(permission === "denied" || (opted && !active)) && <p role="status">{w("denied")}</p>}
          {worker === "unavailable" && <small>{w("noNotification")}</small>}
          <button disabled={busy || (!opted && (permission === "denied" || worker !== "ready"))} className="outline" onClick={() => void toggle()}>{w(opted ? "notifyOff" : "notifyOn")}</button>
        </> : <p>{w("noNotification")}</p>}
        {(window.fdPaperDelivery || (!window.fdPaperDevice && supported && active && worker === "ready")) && <>
          <button className="outline" disabled={busy} onClick={() => void testDelivery()}>{w("test")}</button>
          <small role="status" className={result ? undefined : "sr-only"}>{result && w(result)}</small>
        </>}
        <Link to="/messages" className="text-action">{t("消息中心", "Messages")}<IconArrowUpRight size={16} /></Link>
      </section>
      {preferences && <NotificationSettings owner={owner} preferences={preferences} />}
      {local && <section className="panel"><h2><IconDeviceMobile />{w("app")}</h2>
        <a href="https://github.com/henryxu1008/fd-paper-trading/blob/main/docs/paper-exchange/mobile.md"
          rel="noreferrer" target="_blank" className="text-action">{w("how")}<IconArrowUpRight size={16} /></a>
      </section>}
    </div>
    {error && <p role="alert" className="down">{error}</p>}
  </section>;
}

export default function Mobile() {
  return <Protected>{wallet => <Settings key={wallet.user.id} owner={wallet.user.id}
    preferences={wallet.inbox?.preferences} />}</Protected>;
}
