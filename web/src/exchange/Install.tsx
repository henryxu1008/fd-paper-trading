import { useState } from "react";
import { createPortal } from "react-dom";
import { IconBrandAndroid, IconBrandApple, IconDeviceDesktop, IconDeviceMobileCheck, IconDownload } from "@tabler/icons-react";
import { useInstall } from "./installState";
import { useTrial } from "./TrialProvider";
import { trialHomeText } from "./locales/trialHome";
import { Dialog } from "./Dialog";
import { useT } from "./language";
import "./install.css";

export function InstallButton({ className = "outline" }: { className?: string }) {
  const trial = useTrial();
  const t = useT();
  const [open, setOpen] = useState(false);
  const { prompt, installed } = useInstall();
  const title = installed ? t("已安装 FD Paper", "FD Paper installed") : t("安装 FD Paper", "Install FD Paper");

  async function install() {
    if (!prompt) return;
    useInstall.setState({ prompt: undefined });
    try {
      await prompt.prompt();
      if ((await prompt.userChoice).outcome === "accepted") setOpen(false);
    } catch {
      // The browser may have invalidated the one-shot event. Keep the
      // manual installation steps visible.
    }
  }

  return <>
    <button type="button" className={className} aria-haspopup="dialog" onClick={() => setOpen(true)}>
      {installed ? <IconDeviceMobileCheck size={18} /> : <IconDownload size={18} />}{title}
    </button>
    {open && createPortal(<Dialog title={title} close={() => setOpen(false)}>
      <div className="money-form install-guide">
        {!installed && <>
          <p>{t("将交易工作台添加到主屏幕或桌面，直接从图标启动。", "Add the trading workspace to your home screen or desktop for quick access.")}</p>
          {prompt && <button className="primary" type="button" onClick={() => void install()}>
            <IconDownload size={18} />{t("立即安装", "Install now")}
          </button>}
          <dl>
            <dt><IconBrandApple />iPhone · iPad</dt>
            <dd>{t("在 Safari 中打开，点「分享」再选「添加到主屏幕」。", "In Safari, tap Share, then Add to Home Screen.")}</dd>
            <dt><IconBrandAndroid />Android</dt>
            <dd>{t("打开 Chrome 菜单，选择「添加到主屏幕」或「安装应用」。", "In the Chrome menu, choose Add to Home screen or Install app.")}</dd>
            <dt><IconDeviceDesktop />Chrome · Edge</dt>
            <dd>{t("点击地址栏中的安装图标，或在浏览器菜单中选择安装。", "Use the install icon in the address bar or the browser menu.")}</dd>
          </dl>
        </>}
        <p>{trial === false ? t("需要连接交易服务才能查看行情和下单。此设备上的本机地址无法从其他设备访问。", "Quotes and orders require a connection to the trading service. Other devices cannot access this device’s localhost.") :
          trialHomeText(t)("network")}</p>
      </div>
    </Dialog>, document.body)}
  </>;
}
