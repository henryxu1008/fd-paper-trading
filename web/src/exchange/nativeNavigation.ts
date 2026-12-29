import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { pages } from "./routes";

declare global {
  interface Window {
    fdPaperNavigation?: { postMessage(message: "ready"): void };
    fdPaperNavigate?: (route: string) => boolean;
  }
}

// No externally supplied URL, order fields or JavaScript. Keep the same
// ExchangeProvider (and its in-flight command) across native launches.
export function useNativeNavigation() {
  const navigate = useNavigate();
  useEffect(() => {
    const bridge = window.fdPaperNavigation;
    if (!bridge) return;
    const open = (route: string) => {
      if (route !== "quick" && route !== "messages") return false;
      navigate(pages[route]);
      return true;
    };
    window.fdPaperNavigate = open;
    try { bridge.postMessage("ready"); } catch { /* The tab can be closing. */ }
    return () => {
      if (window.fdPaperNavigate === open) delete window.fdPaperNavigate;
    };
  }, [navigate]);
}
