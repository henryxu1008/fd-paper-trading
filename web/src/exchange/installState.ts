import { create } from "zustand";

interface InstallPrompt extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

export const useInstall = create<{ prompt?: InstallPrompt; installed: boolean }>(() => ({ installed: false }));

export function setupInstallation() {
  useInstall.setState({
    installed: !!window.matchMedia?.("(display-mode: standalone)").matches ||
      !!(navigator as Navigator & { standalone?: boolean }).standalone,
  });
  // Capture before the lazy app loads. This one-shot event belongs to the
  // window even if several buttons are rendered or the user changes routes.
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    useInstall.setState({ prompt: event as InstallPrompt });
  });
  window.addEventListener("appinstalled", () => useInstall.setState({ installed: true, prompt: undefined }));
  if (import.meta.env.PROD && "serviceWorker" in navigator) {
    // Never reload an open ticket during an update. The worker only provides
    // an offline notice. Navigations always fetch the current app when online.
    void navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).catch(() => {
      // Private browsing or browser policies can disable the optional worker.
    });
  }
}
