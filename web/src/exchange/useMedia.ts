import { useCallback, useMemo, useSyncExternalStore } from "react";

// Keep visibility-dependent behavior in sync with CSS, including rotations.
export function useMedia(query: string) {
  const media = useMemo(() => window.matchMedia?.(query), [query]);
  const subscribe = useCallback((notify: () => void) => {
    media?.addEventListener?.("change", notify);
    return () => media?.removeEventListener?.("change", notify);
  }, [media]);
  return useSyncExternalStore(subscribe, () => media?.matches ?? false);
}
