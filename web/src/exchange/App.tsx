import { lazy, Suspense, useEffect, useMemo } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { ExchangeProvider } from "./data";
import { useAuth } from "../store/auth";
import { observeNotificationSession } from "./device";
import { useT } from "./language";
import { Loading } from "./ui";
import Home from "./Home";
import Shell from "./Shell";
import { Markets } from "./Markets";
import { Auth, Registration } from "./Auth";
import { ModeRoute, TrialProvider } from "./TrialProvider";
import { Wallet, ProfilePage } from "./Wallet";
import { pages, products } from "./routes";
import "./exchange.css";

const Quick = lazy(() => import("./Quick"));
const Terminal = lazy(() => import("./Terminal"));
const Recover = lazy(() => import("./Recover"));
const Activities = lazy(() => import("./Activities"));
// Keep paths shared with the safe login return list. Each screen still has
// its own lazy chunk and suspense boundary.
const screens = [
  [pages.funding, lazy(() => import("./FundingCenter"))],
  [pages.data, lazy(() => import("./DataCenter"))],
  [pages.accounting, lazy(() => import("./Accounting"))],
  [pages.social, lazy(() => import("./Social").then(mod => ({ default: mod.Social })))],
  [pages.research, lazy(() => import("./Research"))],
  [pages.leaders, lazy(() => import("./Leaders"))],
  [pages.strategies, lazy(() => import("./Strategies"))],
  [pages.bots, lazy(() => import("./Bots"))],
  [pages.stress, lazy(() => import("./Stress"))],
  [pages.support, lazy(() => import("./Support"))],
  [pages.activities, Activities],
  [pages.messages, lazy(() => import("./Messages"))],
  [pages.orders, lazy(() => import("./Orders"))],
  [pages.orderCenter, lazy(() => import("./OrderCenter"))],
  [pages.review, lazy(() => import("./Review"))],
  [pages.security, lazy(() => import("./Security"))],
  [pages.admin, lazy(() => import("./Admin"))],
  [pages.adminIdentity, lazy(() => import("./AdminIdentityReviews"))],
  [pages.adminNile, lazy(() => import("./NileReconciliation"))],
  [pages.adminRealFunding, lazy(() => import("./RealFunding"))],
  [pages.assistant, lazy(() => import("./Assistant"))],
  [pages.quick, Quick],
  [pages.quick + "/:symbol", Quick],
  [pages.mobile, lazy(() => import("./Mobile"))],
  [pages.journal, lazy(() => import("./Journal"))],
  [pages.discipline, lazy(() => import("./Discipline"))],
] as const;
const localScreens = [
  [pages.developer, lazy(() => import("./Developer"))],
  [pages.connections, lazy(() => import("./Connections"))],
  [pages.venues, lazy(() => import("./Venues"))],
] as const;
const createCache = () => new QueryClient({
  defaultOptions: { mutations: { networkMode: "always", retry: false }, queries: {
    networkMode: window.fdPaperDevice ? "always" : "online",
    retry: (count, err) => count < 1 && !(isAxiosError(err) && err.response && err.response.status < 500),
    refetchOnWindowFocus: true,
  } },
});

function Missing() {
  const t = useT();
  return <section className="empty"><h1>{t("找不到页面", "Page not found")}</h1>
    <Link className="primary" to="/">{t("返回首页", "Back home")}</Link>
  </section>;
}

let nextSession = 0;

export default function ExchangeApp() {
  const token = useAuth(state => state.token);
  useEffect(observeNotificationSession, []);
  // A new session gets new observers, stream, pending UI and forms even on a
  // direct account switch. Keep credentials out of React keys and query keys.
  const session = useMemo(() => ({ id: ++nextSession, cache: createCache() }), [token]);
  return <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <QueryClientProvider key={session.id} client={session.cache}>
      <TrialProvider><ExchangeProvider>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<Home />} />
            <Route path={pages.markets} element={<Markets />} />
            {screens.map(([path, Screen]) =>
              <Route key={path} path={path}
                element={<Suspense fallback={<Loading />}><Screen /></Suspense>} />)}
            {localScreens.map(([path, Screen]) =>
              <Route key={path} path={path}
                element={<ModeRoute localOnly><Suspense fallback={<Loading />}><Screen /></Suspense></ModeRoute>} />)}
            <Route path="login" element={<Auth key="login" />} />
            <Route path="register" element={<Registration />} />
            <Route path={pages.account} element={<ProfilePage />} />
            <Route path={pages.invites} element={<ModeRoute localOnly><Suspense fallback={<Loading />}><Activities invites /></Suspense></ModeRoute>} />
            <Route path="recover" element={<ModeRoute><Suspense fallback={<Loading />}><Recover /></Suspense></ModeRoute>} />
            <Route path={pages.wallet} element={<Wallet />} />
            {(["spot", "futures", "options"] as const).map(product => {
              const path = products[product];
              return <Route key={product} path={path}>
                <Route index element={<Navigate to={product === "spot" ? "BTCUSDT" : "XAUUSD"} replace />} />
                <Route path=":symbol" element={<Suspense fallback={<Loading />}>
                  <Terminal product={product} />
                </Suspense>} />
              </Route>;
            })}
            <Route path="m" element={<Navigate to="/" replace />} />
            <Route path="*" element={<Missing />} />
          </Route>
        </Routes>
      </ExchangeProvider></TrialProvider>
    </QueryClientProvider>
  </BrowserRouter>;
}
