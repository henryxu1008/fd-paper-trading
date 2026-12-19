import { lazy, Suspense } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { ExchangeProvider } from "./data";
import { useT } from "./language";
import { Loading } from "./ui";
import Home from "./Home";
import Shell from "./Shell";
import { Markets } from "./Markets";
import { Auth } from "./Auth";
import { Wallet, ProfilePage } from "./Wallet";
import { pages, products } from "./routes";
import "./exchange.css";

const Terminal = lazy(() => import("./Terminal"));
const Leaders = lazy(() => import("./Leaders"));
const Messages = lazy(() => import("./Messages"));
const Orders = lazy(() => import("./Orders"));
const Review = lazy(() => import("./Review"));
const Security = lazy(() => import("./Security"));
const Admin = lazy(() => import("./Admin"));
const Assistant = lazy(() => import("./Assistant"));
const Mobile = lazy(() => import("./Mobile"));
const Developer = lazy(() => import("./Developer"));
const Recover = lazy(() => import("./Recover"));
const Strategies = lazy(() => import("./Strategies"));
const DataCenter = lazy(() => import("./DataCenter"));
const Accounting = lazy(() => import("./Accounting"));
const Social = lazy(() => import("./Social").then(mod => ({ default: mod.Social })));
const Research = lazy(() => import("./Research"));
const Bots = lazy(() => import("./Bots"));
const Stress = lazy(() => import("./Stress"));
const Activities = lazy(() => import("./Activities"));
const Support = lazy(() => import("./Support"));
const cache = new QueryClient({
  defaultOptions: { queries: {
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

export default function ExchangeApp() {
  return <QueryClientProvider client={cache}>
    <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        <Routes>
          <Route element={<Shell />}>
            <Route index element={<Home />} />
            <Route path={pages.markets} element={<Markets />} />
            <Route path={pages.data} element={<Suspense fallback={<Loading />}><DataCenter /></Suspense>} />
            <Route path={pages.accounting} element={<Suspense fallback={<Loading />}><Accounting /></Suspense>} />
            <Route path={pages.social} element={<Suspense fallback={<Loading />}><Social /></Suspense>} />
            <Route path={pages.research} element={<Suspense fallback={<Loading />}><Research /></Suspense>} />
            <Route path={pages.leaders} element={<Suspense fallback={<Loading />}><Leaders /></Suspense>} />
            <Route path="login" element={<Auth key="login" />} />
            <Route path="register" element={<Auth key="register" register />} />
            <Route path={pages.account} element={<ProfilePage />} />
            <Route path={pages.strategies} element={<Suspense fallback={<Loading />}><Strategies /></Suspense>} />
            <Route path={pages.bots} element={<Suspense fallback={<Loading />}><Bots /></Suspense>} />
            <Route path={pages.stress} element={<Suspense fallback={<Loading />}><Stress /></Suspense>} />
            <Route path={pages.support} element={<Suspense fallback={<Loading />}><Support /></Suspense>} />
            <Route path={pages.activities} element={<Suspense fallback={<Loading />}><Activities /></Suspense>} />
            <Route path={pages.invites} element={<Suspense fallback={<Loading />}><Activities invites /></Suspense>} />
            <Route path={pages.messages} element={<Suspense fallback={<Loading />}><Messages /></Suspense>} />
            <Route path={pages.orders} element={<Suspense fallback={<Loading />}><Orders /></Suspense>} />
            <Route path={pages.review} element={<Suspense fallback={<Loading />}><Review /></Suspense>} />
            <Route path={pages.security} element={<Suspense fallback={<Loading />}><Security /></Suspense>} />
            <Route path={pages.admin} element={<Suspense fallback={<Loading />}><Admin /></Suspense>} />
            <Route path={pages.assistant} element={<Suspense fallback={<Loading />}><Assistant /></Suspense>} />
            <Route path={pages.mobile} element={<Suspense fallback={<Loading />}><Mobile /></Suspense>} />
            <Route path={pages.developer} element={<Suspense fallback={<Loading />}><Developer /></Suspense>} />
            <Route path="recover" element={<Suspense fallback={<Loading />}><Recover /></Suspense>} />
            <Route path={pages.wallet} element={<Wallet />} />
            {(["spot", "futures", "options"] as const).map(product => {
              const path = products[product];
              return <Route key={product} path={path}>
                <Route index element={<Navigate to={product === "spot" ? "BTCUSDT" : "XAUUSD"} replace />} />
                <Route path=":symbol" element={<Suspense fallback={<Loading />}>
                  <Terminal key={product} product={product} />
                </Suspense>} />
              </Route>;
            })}
            <Route path="m" element={<Navigate to="/" replace />} />
            <Route path="*" element={<Missing />} />
          </Route>
        </Routes>
      </ExchangeProvider>
    </BrowserRouter>
  </QueryClientProvider>;
}
