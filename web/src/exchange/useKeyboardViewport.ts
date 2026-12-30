import { useEffect } from "react";
import { useMedia } from "./useMedia";

// Some mobile browsers resize the visual viewport alone. Keep fixed dialogs
// within it, and don't make toggles or range controls hide the bottom dock.
export function useKeyboardViewport() {
  const mobile = useMedia("(max-width: 700px), (pointer: coarse)");
  useEffect(() => {
    if (!mobile) return;
    const root = document.documentElement;
    const viewport = window.visualViewport;
    let frame = 0;
    function reset() {
      root.removeAttribute("data-editing");
      for (const key of ["--keyboard-inset", "--viewport-top", "--visible-height"])
        root.style.removeProperty(key);
    }
    function measure() {
      frame = 0;
      const input = document.activeElement;
      if (!(input instanceof HTMLElement) ||
          !input.matches("input:read-write,textarea:read-write,[contenteditable=true]")) return reset();
      root.setAttribute("data-editing", "");
      if (!viewport || viewport.scale !== 1) {
        root.style.removeProperty("--keyboard-inset");
        root.style.removeProperty("--viewport-top");
        root.style.removeProperty("--visible-height");
        return;
      }
      const { height, offsetTop } = viewport;
      const inset = Math.max(0, window.innerHeight - height - offsetTop);
      root.style.setProperty("--keyboard-inset", inset + "px");
      root.style.setProperty("--viewport-top", offsetTop + "px");
      root.style.setProperty("--visible-height", height + "px");
      const rect = input.getBoundingClientRect();
      if (inset > 0 && (rect.top < offsetTop || rect.bottom > offsetTop + height))
        input.scrollIntoView({ block: "center", inline: "nearest" });
    }
    function schedule() {
      if (!frame) frame = window.requestAnimationFrame(measure);
    }
    document.addEventListener("focusin", schedule);
    document.addEventListener("focusout", schedule);
    viewport?.addEventListener("resize", schedule);
    window.addEventListener("pageshow", schedule);
    schedule();
    return () => {
      document.removeEventListener("focusin", schedule);
      document.removeEventListener("focusout", schedule);
      viewport?.removeEventListener("resize", schedule);
      window.removeEventListener("pageshow", schedule);
      window.cancelAnimationFrame(frame);
      reset();
    };
  }, [mobile]);
}
