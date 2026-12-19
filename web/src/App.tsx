import { useEffect } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { useAuth } from "./store/auth";
import { useRealtime } from "./realtime/useRealtime";
import Layout from "./components/Layout";
import ProtectedRoute from "./components/ProtectedRoute";
import Login from "./pages/Login";
import Register from "./pages/Register";
import Dashboard from "./pages/Dashboard";
import OrdersPage from "./pages/OrdersPage";
import OrderDetailPage from "./pages/OrderDetailPage";
import InstrumentPage from "./pages/InstrumentPage";
import StrategiesPage from "./pages/StrategiesPage";
import StrategyDetailPage from "./pages/StrategyDetailPage";
import TokensPage from "./pages/TokensPage";
import MobileApp from "./mobile/MobileApp";
import PaperMarketCenter from "./components/PaperMarketCenter";
import { LOCAL_PAPER, PAPER_EXCHANGE } from "./lib/localPaper";

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1 } },
});

/** Open the realtime WebSocket when authenticated; close it on logout. */
function RealtimeBridge() {
  const token = useAuth((s) => s.token);
  const connect = useRealtime((s) => s.connect);
  const disconnect = useRealtime((s) => s.disconnect);
  useEffect(() => {
    if (token) connect(token);
    else disconnect();
  }, [token, connect, disconnect]);
  return null;
}

function AppContent() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route
        path="/m"
        element={
          <ProtectedRoute>
            <MobileApp />
          </ProtectedRoute>
        }
      />
      <Route
        element={
          <ProtectedRoute>
            <Layout />
          </ProtectedRoute>
        }
      >
        <Route index element={<Dashboard />} />
        <Route path="orders" element={<OrdersPage />} />
        <Route path="orders/:orderId" element={<OrderDetailPage />} />
        <Route path="instruments/:symbol" element={<InstrumentPage />} />
        {LOCAL_PAPER && <Route path="markets" element={<PaperMarketCenter />} />}
        {!LOCAL_PAPER && <>
          <Route path="strategies" element={<StrategiesPage />} />
          <Route path="strategies/:strategyId" element={<StrategyDetailPage />} />
        </>}
        <Route path="settings/tokens" element={<TokensPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter basename={PAPER_EXCHANGE ? "/classic" : "/"}>
        <RealtimeBridge />
        <AppContent />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
