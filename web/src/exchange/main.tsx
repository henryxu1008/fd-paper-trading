import React from "react";
import ReactDOM from "react-dom/client";
import { setupInstallation } from "./installState";

// Each workspace loads its own router and styles. The classic workspace remains a separate entry.
if (/^\/classic(?:\/|$)/.test(window.location.pathname)) {
  void import("../main");
} else {
  setupInstallation();
  const ExchangeApp = React.lazy(() => import("./App"));
  ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
      <React.Suspense fallback={null}><ExchangeApp /></React.Suspense>
    </React.StrictMode>
  );
}
