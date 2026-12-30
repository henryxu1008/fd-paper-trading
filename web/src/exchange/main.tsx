import React from "react";
import ReactDOM from "react-dom/client";
import { setupInstallation } from "./installState";
import { readTrialMode } from "./trialMode";

// Each workspace loads its own router and styles. The classic workspace remains a separate entry.
if (/^\/classic(?:\/|$)/.test(window.location.pathname)) {
  void readTrialMode().then(({ trial }) => {
    if (trial) window.location.replace("/");
    else void import("../main");
  }, () => window.location.replace("/"));
} else {
  setupInstallation();
  const ExchangeApp = React.lazy(() => import("./App"));
  ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
      <React.Suspense fallback={null}><ExchangeApp /></React.Suspense>
    </React.StrictMode>
  );
}
