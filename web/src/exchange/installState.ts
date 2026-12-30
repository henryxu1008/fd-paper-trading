import { create } from "zustand";

interface InstallPrompt extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

type WorkerStatus = "checking" | "ready" | "unavailable";
export const useInstall = create<{ prompt?: InstallPrompt; installed: boolean; worker: WorkerStatus }>(
  () => ({ installed: false, worker: "unavailable" }),
);

async function registerWorker() {
  useInstall.setState({ worker: "checking" });
  try {
    const service = navigator.serviceWorker;
    const registration = await service.register("/sw.js", { updateViaCache: "none" });
    const worker = registration.installing ?? registration.waiting ?? registration.active;
    const check = () => {
      if (registration.active?.state === "activated" || service.controller?.state === "activated") {
        useInstall.setState({ worker: "ready" });
      } else if (!worker || worker.state === "redundant") useInstall.setState({ worker: "unavailable" });
    };
    service.addEventListener("controllerchange", check);
    worker?.addEventListener("statechange", check);
    check();
  } catch {
    useInstall.setState({ worker: "unavailable" });
  }
}

export function setupInstallation() {
  const display = window.matchMedia?.("(display-mode: standalone)");
  const detect = () => {
    const installed = !!display?.matches || !!(navigator as Navigator & { standalone?: boolean }).standalone;
    useInstall.setState(installed ? { installed, prompt: undefined } : { installed });
  };
  detect();
  display?.addEventListener?.("change", detect);
  // Capture before the lazy app loads. This one-shot event belongs to the
  // window even if several buttons are rendered or the user changes routes.
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    useInstall.setState({ prompt: event as InstallPrompt, installed: false });
  });
  window.addEventListener("appinstalled", () => useInstall.setState({ installed: true, prompt: undefined }));
  if (import.meta.env.PROD && "serviceWorker" in navigator) {
    // Never reload an open ticket during an update. The worker only provides
    // an offline notice. Navigations always fetch the current app when online.
    void registerWorker();
  }
}
