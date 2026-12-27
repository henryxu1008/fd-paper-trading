import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

// An Android device using USB port forwarding can reach the venue even with
// no external network. Its WebView uses the actual HTTP / WS results instead.
export const disconnected = () => !window.fdPaperDevice && navigator.onLine === false;

export function useVenueConnection() {
  const client = useQueryClient();
  const [link, setLink] = useState({ offline: disconnected(), resumed: 0 });
  useEffect(() => {
    function resume() {
      if (document.hidden || disconnected()) return;
      // Require a new frame (or successful poll) for both the wallet and the
      // order book before accepting another order. Never resend a command.
      const resumed = Date.now();
      setLink({ offline: false, resumed });
      // Do not let an in-flight poll from before suspension bless stale data.
      // Reverting to the pre-fetch state would discard newer socket frames
      // written while the request was in flight.
      void client.cancelQueries({ queryKey: ["exchange", "markets"], type: "active" }, { revert: false });
      void client.cancelQueries({ queryKey: ["exchange", "portfolio"], exact: true, type: "active" }, { revert: false });
      void client.refetchQueries({ queryKey: ["exchange", "markets"], type: "active" });
      void client.refetchQueries({ queryKey: ["exchange", "portfolio"], exact: true, type: "active" });
    }
    function offline() {
      if (!window.fdPaperDevice) setLink({ offline: true, resumed: 0 });
    }
    function restore(event: PageTransitionEvent) { if (event.persisted) resume(); }
    window.addEventListener("online", resume);
    window.addEventListener("offline", offline);
    window.addEventListener("pageshow", restore);
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", offline);
      window.removeEventListener("pageshow", restore);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [client]);
  return link;
}
