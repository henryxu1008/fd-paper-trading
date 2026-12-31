import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { IconMessageCircle, IconX } from "@tabler/icons-react";
import { useExchange } from "./data";
import { useT } from "./language";
import { pages } from "./routes";
import { SupportChatContext } from "./supportChatContext";
import { Loading } from "./ui";
import "./floating-support.css";

const Conversation = lazy(() => import("./Support").then(module => ({ default: module.FloatingDepositConversation })));

export function FloatingSupport({ children }: { children: ReactNode }) {
  const t = useT();
  const { signedIn } = useExchange();
  const { pathname, search, hash } = useLocation();
  const [opened, setOpened] = useState(false);
  const [visible, setVisible] = useState(false);
  const trigger = useRef<HTMLElement | null>(null);
  const dismiss = useRef<HTMLButtonElement>(null);
  const dedicatedChat = pathname === pages.support && new URLSearchParams(search).get("chat") === "deposit";
  const showPanel = visible && !dedicatedChat;
  const title = t("在线客服", "Support");

  useEffect(() => {
    if (showPanel) dismiss.current?.focus();
  }, [showPanel]);

  function show(from: HTMLElement) {
    trigger.current = from;
    setOpened(true);
    setVisible(true);
  }

  function close() {
    setVisible(false);
    requestAnimationFrame(() => trigger.current?.focus());
  }

  return <SupportChatContext.Provider value={show}>
    {children}
    {!dedicatedChat && <button type="button" className="floating-support-launcher" hidden={showPanel}
      aria-label={title} aria-expanded={showPanel} aria-controls={opened ? "floating-support-panel" : undefined}
      onClick={event => show(event.currentTarget)}><IconMessageCircle size={24} aria-hidden="true" /></button>}
    {opened && <section id="floating-support-panel" role="dialog" aria-labelledby="floating-support-title"
      className={"panel floating-support-panel" + (signedIn ? "" : " guest")} hidden={!showPanel}
      onKeyDown={event => {
        if (event.key === "Escape") {
          event.stopPropagation();
          close();
        }
      }}>
      <header>
        <h2 id="floating-support-title"><IconMessageCircle size={21} aria-hidden="true" />{title}</h2>
        <button type="button" className="icon-button" ref={dismiss} aria-label={t("关闭客服", "Close support")}
          onClick={close}><IconX size={20} aria-hidden="true" /></button>
      </header>
      {signedIn ? <Suspense fallback={<Loading />}><Conversation paused={!showPanel} /></Suspense> :
        <div className="floating-support-signin">
          <p>{t("登录后可向客服发送消息。", "Sign in to send a message to support.")}</p>
          <Link className="primary" to="/login" state={{ from: pathname + search + hash }}
            onClick={() => setVisible(false)}>{t("登录", "Log in")}</Link>
        </div>}
    </section>}
  </SupportChatContext.Provider>;
}
