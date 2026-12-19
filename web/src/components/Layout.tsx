import { Link, NavLink, Outlet, useNavigate } from "react-router-dom";
import { useAuth } from "../store/auth";
import AccountSwitcher from "./AccountSwitcher";
import SymbolSearch from "./SymbolSearch";
import { LOCAL_PAPER, PAPER_EXCHANGE } from "../lib/localPaper";

export default function Layout() {
  const logout = useAuth((s) => s.logout);
  const navigate = useNavigate();

  function handleLogout() {
    logout();
    navigate("/login", { replace: true });
  }

  return (
    <div style={{ minHeight: "100vh" }}>
      <header
        style={{
          display: "flex",
          gap: 16,
          alignItems: "center",
          padding: "10px 16px",
          borderBottom: "1px solid var(--border)",
          background: "var(--panel)",
          flexWrap: "wrap",
        }}
      >
        {PAPER_EXCHANGE && <a href="/">返回 FD Paper</a>}
        <strong style={{ fontSize: 16 }}>{LOCAL_PAPER ? "Paper Trading" : "fd-paper-trading"}</strong>
        {LOCAL_PAPER && <span className="muted">模拟行情 · 虚拟资金</span>}
        <nav style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          {LOCAL_PAPER && <NavLink to="/markets">行情中心</NavLink>}
          {LOCAL_PAPER && <NavLink to="/instruments/BTC-USD">交易终端</NavLink>}
          <NavLink to="/orders">Orders</NavLink>
          {!LOCAL_PAPER && <NavLink to="/strategies">Strategies</NavLink>}
          <NavLink to="/settings/tokens">API tokens</NavLink>
        </nav>
        <div style={{ flex: 1, minWidth: 220, maxWidth: 360 }}>
          <SymbolSearch />
        </div>
        <AccountSwitcher />
        <Link to="/m" className="muted" style={{ fontSize: 13 }}>
          Mobile
        </Link>
        <button className="secondary" onClick={handleLogout}>
          Log out
        </button>
      </header>
      <main style={{ padding: 16, maxWidth: LOCAL_PAPER ? 1500 : 1200, margin: "0 auto" }}>
        <Outlet />
      </main>
    </div>
  );
}
