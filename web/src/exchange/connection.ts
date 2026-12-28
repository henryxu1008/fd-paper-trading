import { useCallback, useEffect, useRef, useState } from "react";
import { hashKey, useQueryClient, type QueryKey } from "@tanstack/react-query";

// An Android device using USB port forwarding can reach the venue even with
// no external network. Its WebView uses the actual HTTP / WS results instead.
export const disconnected = () => !window.fdPaperDevice && navigator.onLine === false;

export function useVenueConnection() {
  const client = useQueryClient();
  const epoch = useRef(0);
  // Foreground visibility and the refresh barrier must change together. An
  // independent visibility listener can deliver an already-read reminder before
  // React commits the refresh. Suspending alone keeps the socket subscribed.
  const [{ link, hidden }, setView] = useState({
    hidden: document.hidden,
    link: { offline: disconnected(), generation: 0, awaiting: (_key: QueryKey): boolean => false },
  });
  // Web Locks and final receipt checks may finish after the page has been
  // suspended. Invalidate their callbacks synchronously, even before React renders.
  const current = useCallback(() =>
    epoch.current === link.generation && !link.offline && !disconnected(), [link]);
  useEffect(() => {
    function suspend() {
      epoch.current++;
      setView(view => view.hidden ? view : { ...view, hidden: true });
    }
    function resume() {
      if (document.hidden) return suspend();
      if (disconnected()) return offline();
      // Require a new frame (or successful poll) for both the wallet and the
      // order book. A timestamp alone is ambiguous after a clock correction
      // or a resume in the same millisecond as a cached write.
      const cache = client.getQueryCache();
      const previous = new WeakMap(cache.findAll({ queryKey: ["exchange"], type: "active" })
        .filter(q => q.queryKey[1] === "markets" || q.queryKey[1] === "portfolio")
        .map(q => [q, q.state.dataUpdateCount] as const));
      const awaiting = (key: QueryKey) => {
        const query = cache.get(hashKey(key));
        return !!query && previous.get(query) === query.state.dataUpdateCount;
      };
      setView({ hidden: false, link: { offline: false, generation: ++epoch.current, awaiting } });
      // Do not let an in-flight poll from before suspension bless stale data.
      // Reverting to the pre-fetch state would discard newer socket frames
      // written while the request was in flight.
      void client.cancelQueries({ queryKey: ["exchange", "markets"], type: "active" }, { revert: false });
      void client.cancelQueries({ queryKey: ["exchange", "portfolio"], exact: true, type: "active" }, { revert: false });
      void client.refetchQueries({ queryKey: ["exchange", "markets"], type: "active" });
      void client.refetchQueries({ queryKey: ["exchange", "portfolio"], exact: true, type: "active" });
    }
    function offline() {
      if (!window.fdPaperDevice)
        setView({ hidden: document.hidden, link: { offline: true, generation: ++epoch.current, awaiting: () => true } });
    }
    function restore(event: PageTransitionEvent) { if (event.persisted) resume(); }
    window.addEventListener("online", resume);
    window.addEventListener("offline", offline);
    window.addEventListener("pageshow", restore);
    window.addEventListener("pagehide", suspend);
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", offline);
      window.removeEventListener("pageshow", restore);
      window.removeEventListener("pagehide", suspend);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [client]);
  return { link, current, hidden };
}
