import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { MainNavigation, Profile } from "./Navigation";
import { TradingMode } from "./Shell";
import { SiteSearch } from "./SiteSearch";
import { pages, tradeSymbol } from "./routes";
import { directory, findPages, routeTitle } from "./navigationModel";
import { translate } from "./language";
import { quotes } from "./fixtures.testdata";

vi.mock("./data", () => ({ useExchange: () => ({ snapshot: quotes }) }));

afterEach(cleanup);

it("shows one trading mode control and keeps live trading unavailable on the trial site", () => {
  const { container } = render(<MemoryRouter><TradingMode local={false} live={false} /></MemoryRouter>);
  const summary = container.querySelector("summary")!;
  expect(summary).toHaveAccessibleName("交易模式 · 模拟交易");
  fireEvent.click(summary);
  expect(screen.getByRole("button", { name: "真实交易 未开通" })).toBeDisabled();
  expect(screen.getByText("订单仅在站内撮合，账户余额不可提现。")).toBeVisible();
  expect(screen.queryByRole("link", { name: "真实交易" })).toBeNull();
  fireEvent.keyDown(summary, { key: "Escape" });
  expect(container.querySelector("details")).not.toHaveAttribute("open");
  expect(summary).toHaveFocus();
});

it("recognizes only local product routes while waiting for market data", () => {
  expect(tradeSymbol("/futures/btcusdt/")).toBe("BTCUSDT");
  expect(tradeSymbol("/options/XAUUSD")).toBe("XAUUSD");
  expect(tradeSymbol("/trade/EURUSD")).toBe("EURUSD");
  for (const path of ["/venues/BTCUSDT", "/trade/BTCUSDT/other", "/trade/TEST?x", "/trade/TEST0"]) {
    expect(tradeSymbol(path)).toBeUndefined();
  }
});

function Location() {
  const { pathname, search, hash } = useLocation();
  return <output>{pathname + search + hash}</output>;
}

function renderNavigation(path = "/", admin = false) {
  const nav = directory("BTCUSDT", true, admin);
  return render(<MemoryRouter initialEntries={[path]} future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>
    <MainNavigation nav={nav} notices={2} />
    <SiteSearch nav={nav} />
    <Profile nav={nav} email="sample@example.invalid" />
    <Location />
  </MemoryRouter>);
}

it("keeps both Nile views out of admin menus and search", () => {
  for (const local of [true, false]) {
    const menu = directory(undefined, true, true, local, true);
    for (const links of [menu.profile.flatMap(group => group.links), menu.searchable]) {
      const paths = links.map(link => link.to);
      expect(paths.some(path => path.startsWith(pages.adminNile))).toBe(false);
      expect(paths).toEqual(expect.arrayContaining([pages.adminIdentity, pages.adminRealFunding]));
    }
    expect(findPages(menu, "Nile")).toEqual([]);
  }
});

it("indexes visible pages once per route, gating management and exchange accounts", () => {
  const admin = directory("BTCUSDT", true, true, true, true);
  const paths = admin.searchable.map(item => item.to);
  expect(paths).toEqual([...new Set(paths)]);
  for (const path of Object.values(pages)) expect(paths.some(to => to.split("?")[0] === path)).toBe(path !== pages.adminNile);
  expect(findPages(directory("BTCUSDT", true, false), "管理后台")).toEqual([]);
  expect(findPages(directory("BTCUSDT", true, true), "实名认证审核")).toEqual([]);
  expect(findPages(directory("BTCUSDT", false, true), "管理后台")).toEqual([]);
  expect(findPages(directory(undefined, false, false), "交易所实盘")).toEqual([]);
  for (const term of ["订单中心", "訂單中心", "注文センター", "Ｏｒｄｅｒ Center"]) {
    expect(findPages(admin, term).map(item => item.to)).toEqual([pages.orders]);
  }
});

it("keeps high-frequency routes on top and groups the remaining tools, including the active symbol", () => {
  renderNavigation("/futures/BTCUSDT?tf=1h&side=short#order");
  const nav = within(screen.getByRole("navigation", { name: "主要导航" }));
  expect(nav.getByRole("link", { name: "订单中心" })).toHaveAttribute("href", "/orders");
  expect(nav.getByRole("link", { name: "合约交易" })).toHaveAttribute("href", "/futures/BTCUSDT?tf=1h&side=short#order");
  expect(nav.getByRole("link", { name: "期权" })).toHaveAttribute("href", "/options/BTCUSDT");
  const more = nav.getByRole("button", { name: "更多" });
  fireEvent.click(more);
  expect(nav.getByRole("heading", { name: "交易与复盘" })).toBeVisible();
  expect(nav.getByRole("link", { name: "AI 交易助手" })).toHaveAttribute("href", "/assistant?symbol=BTCUSDT");
  expect(nav.getByRole("link", { name: /活动与大赛/ })).toHaveTextContent("公告 · 2");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(more).toHaveFocus();
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(screen.getByRole("button", { name: "账户菜单" }));
  expect(screen.queryByRole("link", { name: "管理后台" })).toBeNull();
  expect(screen.getByRole("link", { name: "交易所测试账户" })).toHaveAttribute("href", pages.connections);
});

it("never treats IME acceptance as navigation and handles keyboard activation across groups", () => {
  renderNavigation();
  const search = screen.getByRole("combobox");
  fireEvent.focus(search);
  expect(screen.getByRole("option", { selected: true })).toHaveAttribute("href", "/trade/BTCUSDT");
  fireEvent.keyDown(search, { key: "ArrowDown" });
  expect(screen.getByRole("option", { selected: true })).toHaveAttribute("href", "/orders");
  fireEvent.change(search, { target: { value: "复盘" } });
  fireEvent.keyDown(search, { key: "Enter", isComposing: true });
  expect(screen.getByRole("listbox")).toBeVisible();
  fireEvent.keyDown(search, { key: "Enter" });
  expect(screen.getByRole("status")).toHaveTextContent("/review");
  expect(screen.queryByRole("listbox")).toBeNull();
});

it("keeps a same-symbol ticket intact and never chooses a stale result", () => {
  const path = "/options/BTCUSDT?tf=1h&side=put#order";
  renderNavigation(path);
  const search = screen.getByRole("combobox");
  fireEvent.change(search, { target: { value: "btc" } });
  expect(screen.getByRole("option", { selected: true })).toHaveAttribute("href", path);
  fireEvent.change(search, { target: { value: "nonexistent" } });
  fireEvent.keyDown(search, { key: "Enter" });
  expect(screen.getByRole("status")).toHaveTextContent(path);
  expect(search).not.toHaveAttribute("aria-activedescendant");
  fireEvent.keyDown(search, { key: "Escape" });
  expect(search).toHaveValue("");
});

it("respects open dialogs and typed drafts before taking the keyboard shortcut", async () => {
  const controls = render(<><input aria-label="Quantity" /><dialog open /></>);
  renderNavigation();
  const field = screen.getByRole("combobox");
  const shortcut = { key: "k", code: "KeyK", ctrlKey: true };
  fireEvent.keyDown(document.body, shortcut);
  expect(screen.queryByRole("listbox")).toBeNull();
  controls.rerender(<input aria-label="Quantity" />);
  const size = screen.getByLabelText("Quantity");
  size.focus();
  fireEvent.keyDown(size, shortcut);
  expect(size).toHaveFocus();
  expect(screen.queryByRole("listbox")).toBeNull();
  size.blur();
  fireEvent.keyDown(document.body, shortcut);
  await waitFor(() => expect(field).toHaveFocus());
  expect(screen.getByRole("listbox")).toBeVisible();
  fireEvent.keyUp(field, shortcut);
});

it("finds actions by task in each locale and names the current screen", () => {
  const nav = directory("ETHUSDT", true, false);
  for (const term of ["改单", "撤单", "Amend price", "注文変更", "撤單"]) {
    expect(findPages(nav, term).map(row => row.to)).toContain("/wallet?tab=orders");
  }
  expect(findPages(nav, "量化工作站").map(row => row.to)).toEqual(["/research"]);
  expect(routeTitle("/futures/ethusdt", translate.en)).toBe("ETHUSDT · Perpetual");
  expect(routeTitle("/orders/", translate.zh)).toBe("订单中心");
  expect(routeTitle("/venues", translate.en)).toBe("Live accounts");
  expect(routeTitle("/account/unknown", translate.en)).toBeUndefined();
});

it("does not dismiss a new keyboard search when an earlier product transition commits", async () => {
  const shortcut = { key: "k", code: "KeyK", ctrlKey: true, bubbles: true, cancelable: true };
  function SwitchProduct() {
    const navigate = useNavigate();
    return <button onClick={() => {
      navigate("/futures/BTCUSDT");
      // BrowserRouter publishes the URL before the transition commits the
      // new route. A shortcut in that interval belongs to the new screen.
      document.body.dispatchEvent(new KeyboardEvent("keydown", shortcut));
    }}>Switch</button>;
  }
  render(<MemoryRouter initialEntries={["/trade/BTCUSDT"]}
    future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <SwitchProduct />
    <SiteSearch nav={directory("BTCUSDT", false, false)} />
    <Location />
  </MemoryRouter>);
  fireEvent.click(screen.getByText("Switch"));
  const input = screen.getByRole("combobox");
  fireEvent.keyUp(input, shortcut);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("/futures/BTCUSDT"));
  expect(input).toHaveFocus();
  expect(input).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("option", { selected: true })).toHaveAttribute("href", "/futures/BTCUSDT");
  fireEvent(window, new PopStateEvent("popstate"));
  expect(input).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("listbox")).toBeNull();
});
