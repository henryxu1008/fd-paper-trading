import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import { MobileDock } from "./Navigation";
import Terminal from "./Terminal";
import { Wallet } from "./Wallet";
import Leaders from "./Leaders";
import { Auth } from "./Auth";
import { useLanguage } from "./language";
import { afterLogin } from "./routes";
import type { Portfolio, Product, Snapshot } from "./types";
import type { DisciplineState } from "./disciplineState";

const mock = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock("../api/client", () => ({ api: mock }));
// Canvas is checked in the rendered browser. Here only the HTTP requests and account transitions matter.
vi.mock("./TradingChart", () => ({ default: () => null }));
vi.mock("lightweight-charts", () => ({
  ColorType: { Solid: "solid" },
  createChart: () => ({
    addAreaSeries: () => ({ setData: vi.fn() }),
    timeScale: () => ({ fitContent: vi.fn() }), remove: vi.fn(),
  }),
}));

let account: Portfolio;
let limits: DisciplineState;
let market: Snapshot;
let cache: QueryClient;

function HistoryControls() {
  const navigate = useNavigate();
  return <>
    <button onClick={() => navigate(-1)}>Back</button>
    <button onClick={() => navigate(1)}>Forward</button>
    <MobileDock />
  </>;
}

function app(product: Product = "spot", initial?: string, previous?: string) {
  const path = product === "spot" ? "trade" : product;
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={previous && initial ? [previous, initial] : [initial || `/${path}/BTCUSDT`]}
      future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider>
        {previous && <HistoryControls />}
        <Routes>
          <Route path={`/${path}/:symbol`} element={<Terminal product={product} />} />
          <Route path="/wallet" element={<Wallet />} />
          <Route path="/copy-trading" element={<Leaders />} />
          <Route path="/login" element={<Auth />} />
        </Routes>
      </ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(button(name));
const enter = (name: string, value: string) => fireEvent.change(screen.getByRole("textbox", { name }), { target: { value } });

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  useAuth.getState().setToken("local-fixture");
  useLanguage.getState().set("zh");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  market = quotes;
  account = wallet;
  limits = {
    now: 8200, day_start: 0, day_end: 86400, version: 0, orders: 0, realized_pnl: "0",
    max_orders: null, max_loss: null, cooldown_until: null, blocked: [],
  };
  mock.post.mockReset().mockResolvedValue({ data: { event: "BUY", id: "filled", replayed: false } });
  mock.put.mockReset();
  mock.get.mockReset().mockImplementation(async (path: string) => ({
    data: path.endsWith("/markets") ? market : path.endsWith("/discipline") ? limits : account,
  }));
  HTMLElement.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  vi.restoreAllMocks();
});

describe("local trading experience", () => {
  it.each([400, 429])("keeps only the rejected ticket editable after HTTP %s and requires a fresh preview", async status => {
    const original = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    try {
      app();
      await screen.findByRole("button", { name: "练习买入 BTC" });
      mock.post.mockRejectedValueOnce({ isAxiosError: true, response: { status } });
      click("限价单");
      enter("委托价格 USDT", "45000");
      enter("数量 BTC", "0.001");
      click("练习买入 BTC");
      const preview = await screen.findByRole("button", { name: "预览练习订单" });
      expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("0.001");
      expect(screen.getByRole("textbox", { name: "委托价格 USDT" })).toHaveValue("45000");
      enter("数量 BTC", "0.002");
      fireEvent.click(preview);
      expect(screen.getByRole("dialog")).toHaveTextContent("0.002");
      expect(mock.post).toHaveBeenCalledTimes(1);
      click("确认练习下单");
      await waitFor(() => expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue(""));
      expect(button("练习买入 BTC")).toBeEnabled();
      expect(mock.post).toHaveBeenCalledTimes(2);
      expect(mock.post.mock.calls[1][1].request_id).not.toBe(mock.post.mock.calls[0][1].request_id);
    } finally { HTMLDialogElement.prototype.showModal = original; }
  });

  it.each(["BUY", "HOLD"])("distinguishes a %s receipt from a delayed wallet and never resends", async event => {
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    mock.post.mockResolvedValueOnce({ data: { event, id: "original", replayed: false, sequence: 33,
      execution: { product: "spot", symbol: "BTCUSDT" } } });
    enter("数量 BTC", "0.001");
    click("练习买入 BTC");
    const sync = await screen.findByRole("button", { name: "正在同步账户…" });
    expect(sync).toBeDisabled();
    expect(screen.queryByRole("button", { name: "正在提交…" })).toBeNull();
    expect(screen.getByText(event === "HOLD" ? "已挂单" : "已成交")).toBeVisible();
    expect(screen.getByRole("link", { name: "订单详情" })).toHaveAttribute("href", "/orders?order_id=original");
    fireEvent.click(sync);
    expect(mock.post).toHaveBeenCalledTimes(1);
    act(() => { cache.setQueryData(["exchange", "portfolio"], { ...wallet, sequence: 33 }); });
    expect(await screen.findByRole("button", { name: "练习买入 BTC" })).toBeEnabled();
    expect(screen.queryByRole("link", { name: "订单详情" })).toBeNull();
  });

  it("stops announcing submission after a receipt even when Web Locks releases last", async () => {
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    vi.spyOn(navigator.locks, "request").mockImplementation(async (name, _opts, grant) => {
      const committed = await grant!({ name, mode: "exclusive" });
      await gate;
      return committed;
    });
    account = { ...wallet, sequence: 33 };
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    mock.post.mockResolvedValueOnce({ data: { event: "BUY", id: "original", replayed: true, sequence: 33,
      execution: { product: "spot", symbol: "BTCUSDT", remaining: "0.001" } } });
    enter("数量 BTC", "0.002");
    click("练习买入 BTC");
    expect(await screen.findByRole("button", { name: "正在同步账户…" })).toBeDisabled();
    expect(screen.getByText("部分成交")).toBeVisible();
    expect(screen.queryByRole("button", { name: "正在提交…" })).toBeNull();
    await act(async () => release());
    expect(await screen.findByRole("button", { name: "练习买入 BTC" })).toBeEnabled();
    expect(mock.post).toHaveBeenCalledTimes(1);
  });

  it.each([["止损价 USDT", "45000"], ["移动止损 %", "2"]])("shows %s as a reservation in both ticket and preview", async (field, value) => {
    const original = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    localStorage.setItem("fd-practice:" + wallet.user.id + ":swipe", "1");
    try {
      app("spot", "/trade/BTCUSDT?side=sell");
      await screen.findByRole("button", { name: "预览练习订单" });
      expect(screen.getByText("预计到账")).toBeVisible();
      click("止盈止损");
      enter(field, value);
      enter("数量 BTC", "0.01");
      expect(screen.getByText("冻结数量").parentElement).toHaveTextContent("0.01 BTC");
      expect(screen.getByText("提交时到账").parentElement).toHaveTextContent("0 USDT");
      click("预览练习订单");
      const dialog = screen.getByRole("dialog");
      expect(dialog).toHaveTextContent("等待触发");
      expect(dialog).toHaveTextContent("触发后按当时盘口撮合");
      expect(dialog).toHaveTextContent("提交时到账0 USDT");
      expect(dialog).toHaveTextContent("冻结数量0.01 BTC");
      expect(screen.queryByText("预计到账")).toBeNull();
      expect(mock.post).not.toHaveBeenCalled();
    } finally { HTMLDialogElement.prototype.showModal = original; }
  });

  it("holds quick orders when trading limits fail, offers retry and never blocks a spot exit", async () => {
    const healthy = mock.get.getMockImplementation()!;
    mock.get.mockImplementation((url: string) => url.endsWith("/discipline")
      ? Promise.reject(new Error("offline")) : healthy(url));
    app();
    await screen.findByRole("button", { name: "重新检查" });
    expect(button("练习买入 BTC")).toBeDisabled();
    expect(screen.getByRole("button", { name: /^买一/ })).toBeDisabled();
    click("卖出");
    expect(await screen.findByRole("button", { name: "练习卖出 BTC" })).toBeEnabled();
    click("买入");
    mock.get.mockImplementation(healthy);
    fireEvent.click(await screen.findByRole("button", { name: "重新检查" }));
    await waitFor(() => expect(button("练习买入 BTC")).toBeEnabled());
    expect(mock.post).not.toHaveBeenCalled();
  });

  it("invalidates an open price review on a same-owner wallet reset", async () => {
    const proto = HTMLDialogElement.prototype, original = proto.showModal;
    proto.showModal = function () { this.open = true; };
    try {
      app();
      await screen.findByRole("button", { name: "练习买入 BTC" });
      enter("数量 BTC", "0.002");
      fireEvent.click(screen.getByRole("button", { name: /^卖一/ }));
      expect(screen.getByRole("textbox", { name: "委托价格 USDT" })).toHaveValue("50001.25");
      click("预览练习订单");
      expect(await screen.findByRole("dialog")).toBeVisible();
      act(() => { cache.setQueryData(["exchange", "portfolio"], { ...account, reset_at: quotes.time }); });
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("");
      expect(button("市价单")).toHaveAttribute("aria-pressed", "true");
      expect(mock.post).not.toHaveBeenCalled();
    } finally { proto.showModal = original; }
  });

  it("drops the previous side if history changes before the lock callback", async () => {
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const lock = vi.spyOn(navigator.locks, "request").mockImplementation(async (name, _opts, grant) => {
      await gate;
      return grant!({ name, mode: "exclusive" });
    });
    app("spot", "/trade/BTCUSDT", "/trade/BTCUSDT?side=sell");
    await screen.findByRole("button", { name: "练习买入 BTC" });
    enter("数量 BTC", "0.001");
    click("练习买入 BTC");
    expect(lock).toHaveBeenCalledTimes(1);
    click("Back");
    await waitFor(() => expect(button("卖出")).toHaveAttribute("aria-pressed", "true"));
    await act(async () => release());
    expect(await screen.findByRole("button", { name: "练习卖出 BTC" })).toBeEnabled();
    expect(mock.post).not.toHaveBeenCalled();
    expect(localStorage.getItem("fd-exchange-pending-v2:" + wallet.user.id)).toBeNull();
  });

  it("limits holding counts and ledger requests to the current pair on demand", async () => {
    account = { ...wallet, holdings: [...wallet.holdings, { ...wallet.holdings[0], symbol: "ETHUSDT" }] };
    const healthy = mock.get.getMockImplementation()!;
    mock.get.mockImplementation((url: string) => url.endsWith("/history") ? { data: wallet.history } : healthy(url));
    app();
    await screen.findByRole("button", { name: "现货持仓 (2)" });
    fireEvent.click(screen.getByLabelText(/仅看当前交易对/));
    expect(button("现货持仓 (1)")).toBeVisible();
    click("资金流水");
    expect(screen.getByLabelText("交易对筛选")).toBeDisabled();
    await waitFor(() => expect(mock.get).toHaveBeenCalledWith("/exchange/history",
      expect.objectContaining({ params: expect.objectContaining({ symbol: "BTCUSDT" }) })));
    fireEvent.click(screen.getByLabelText(/仅看当前交易对/));
    expect(screen.getByLabelText("交易对筛选")).toBeEnabled();
    expect(button("现货持仓 (2)")).toBeVisible();
  });

  it("does not erase an unsent ticket when a different tab checks a cancellation", async () => {
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    enter("数量 BTC", "0.002");
    const key = "fd-exchange-pending-v2:" + wallet.user.id;
    localStorage.setItem(key, JSON.stringify({ owner: wallet.user.id, request_id: crypto.randomUUID(), kind: "cancel" }));
    fireEvent(window, new Event("storage"));
    await screen.findByRole("button", { name: "结果待核对" });
    expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("0.002");
    localStorage.removeItem(key);
    fireEvent(window, new Event("storage"));
    await screen.findByRole("button", { name: "练习买入 BTC" });
    expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("0.002");
    expect(mock.post).not.toHaveBeenCalled();
  });

  it("isolates account snapshots, clears drafts and never substitutes a changed account", async () => {
    const proto = HTMLDialogElement.prototype, original = proto.showModal;
    proto.showModal = function () { this.open = true; };
    const owner_id = account.user.id;
    const live = { owner_id, accounts: [{
      id: "primary", venue: "okx", review_id: "first", synced_at: 1000, total_usdt: "423",
      balances: [{ asset: "BTC", free: "0.002" }], positions: [], orders: [],
      instruments: [{ product: "spot", symbol: "BTCUSDT", margin_mode: "cash", position_mode: "net" }],
    }] };
    const demo = { owner_id, orders: [], connections: [{ venue: "okx", configured: true, enabled: true }] };
    const previous = mock.get.getMockImplementation()!;
    mock.get.mockImplementation(async (path: string) => path === "/exchange/venues" ? { data: structuredClone(live) }
      : path === "/exchange/connections" ? { data: demo } : previous(path));
    try {
      app();
      await screen.findByRole("button", { name: "练习买入 BTC" });
      expect(mock.get.mock.calls.some(([path]) => path === "/exchange/venues")).toBe(false);
      enter("数量 BTC", "0.001");
      click("切换交易账户");
      fireEvent.click(await screen.findByRole("button", { name: /OKX Demo/ }));
      expect(screen.queryByRole("textbox", { name: "数量 BTC" })).toBeNull();
      expect(await screen.findByRole("link", { name: /打开账户委托页/ })).toHaveAttribute("href",
        "/connections?venue=okx&symbol=BTCUSDT");
      expect(screen.getByRole("link", { name: "查看该品种订单" })).toHaveAttribute("href",
        "/order-center?environment=demo&venue=okx&symbol=BTCUSDT");
      click("切换交易账户");
      fireEvent.click(await screen.findByRole("button", { name: /OKX · primary/ }));
      expect(await screen.findByText("0.002 BTC")).toBeVisible();
      expect(await screen.findByRole("link", { name: /打开账户委托页/ })).toHaveAttribute("href",
        "/venues?account=primary&tab=orders&instrument=spot-BTCUSDT-cash");
      for (const code of ["KeyP", "KeyA"]) fireEvent.keyDown(document, { key: code.at(-1), code, shiftKey: true });
      expect(screen.queryByRole("dialog")).toBeNull();
      live.accounts[0].review_id = "rebound";
      await cache.invalidateQueries({ queryKey: ["exchange", "portfolio", "venues"] });
      await waitFor(() => expect(screen.queryByRole("link", { name: /打开账户委托页/ })).toBeNull());
      expect(screen.queryByText("0.002 BTC")).toBeNull();
      expect(screen.queryByRole("button", { name: "练习买入 BTC" })).toBeNull();
      click("切换交易账户");
      fireEvent.click(await screen.findByRole("button", { name: /本机练习账户/ }));
      expect(screen.queryByRole("textbox", { name: "数量 BTC" })).toBeNull();
      expect(await screen.findByRole("textbox", { name: "数量 BTC" })).toHaveValue("");
      expect(mock.post).not.toHaveBeenCalled();
    } finally { proto.showModal = original; }
  });

  it("keeps the chosen return route on login and rejects external, recursive and invalid paths", () => {
    for (const url of ["/journal", "/discipline", "/copy-trading?tab=mine", "/wallet?tab=history", "/options/ETHUSDT?tf=1h", "/trade/AAPLUSD?side=sell#order"])
      expect(afterLogin(url)).toBe(url);
    for (const url of ["//outside.invalid", "https://outside.invalid/wallet", "/login", "/trade/..", "/wallet/../login", 1, null])
      expect(afterLogin(url)).toBe("/trade/BTCUSDT");
  });

  it.each([
    ["futures", "short", "开空", "开多"], ["options", "put", "看跌", "看涨"], ["spot", "sell", "卖出", "买入"],
  ] as const)("keeps the %s side at the dock and discards drafts on history changes", async (product, side, down, up) => {
    const path = "/" + (product === "spot" ? "trade" : product) + "/BTCUSDT";
    const deep = path + "?tf=1h&side=" + side + "#order";
    mock.get.mockImplementation(async (url: string, config) => ({ data: url.endsWith("/markets")
      ? { ...quotes, detail: { ...quotes.detail, timeframe: config.params.timeframe } }
      : url.endsWith("/discipline") ? limits : account }));
    app(product, deep, path);
    await screen.findByRole("button", { name: down });
    const quantity = () => screen.getByRole("textbox", { name: "数量 BTC" });
    enter("数量 BTC", "0.001");
    if (product === "options") {
      click("行权价偏移");
      enter("偏移点数 × 0.01", "42");
    }
    if (product === "futures") {
      click("条件单");
      enter("触发价格 USDT", "49000");
    }
    click("Back");
    await waitFor(() => expect(button(up)).toHaveAttribute("aria-pressed", "true"));
    expect(quantity()).toHaveValue("");
    if (product === "options") expect(button("平值")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("textbox", { name: "触发价格 USDT" })).toBeNull();
    if (product !== "options") click("限价单");
    enter("数量 BTC", "0.002");
    click("Forward");
    await waitFor(() => expect(button(down)).toHaveAttribute("aria-pressed", "true"));
    expect(quantity()).toHaveValue("");
    if (product !== "options") expect(button("市价单")).toHaveAttribute("aria-pressed", "true");
    enter("数量 BTC", "0.001");
    const dock = within(screen.getByRole("navigation", { name: "快捷导航" })).getByRole("link", { name: "交易" });
    expect(dock).toHaveAttribute("href", deep);
    fireEvent.click(dock);
    expect(button(down)).toHaveAttribute("aria-pressed", "true");
    expect(quantity()).toHaveValue("0.001");
    expect(mock.post).not.toHaveBeenCalled();
    if (product !== "spot") {
      click("练习" + down + " BTC");
      await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
      expect(mock.post.mock.calls[0][1]).toMatchObject({ product, side: side.toUpperCase(), quantity: "0.001" });
    }
  });

  it("clears a swipe preview when history changes direction", async () => {
    const key = "fd-practice:" + account.user.id + ":swipe";
    const proto = HTMLDialogElement.prototype;
    const original = proto.showModal;
    proto.showModal = function () { this.open = true; };
    localStorage.setItem(key, "1");
    try {
      app("futures", "/futures/BTCUSDT?side=short", "/futures/BTCUSDT?side=long");
      await screen.findByRole("button", { name: "预览练习订单" });
      enter("数量 BTC", "0.001");
      click("预览练习订单");
      expect(await screen.findByRole("dialog")).toBeVisible();
      click("Back");
      await waitFor(() => expect(button("开多")).toHaveAttribute("aria-pressed", "true"));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("");
      expect(mock.post).not.toHaveBeenCalled();
    } finally {
      localStorage.removeItem(key);
      proto.showModal = original;
    }
  });

  it("distinguishes an executable public book from verified depth time", async () => {
    market = { ...quotes, source: "public", markets: [{ ...quotes.markets[0],
      source: "binance_spot", depth_event_at: null }] };
    app();
    expect(await screen.findByText(/盘口时间未核实/)).toBeVisible();
    await waitFor(() => expect(button("练习买入 BTC")).toBeEnabled());
  });

  it("disables both directions of a futures opening during a break", async () => {
    limits = { ...limits, version: 1, cooldown_until: 9100, blocked: ["discipline_cooldown"] };
    app("futures");
    const link = await screen.findByRole("link", { name: /交易纪律/ });
    expect(link).toHaveAttribute("href", "/discipline");
    expect(button("练习开多 BTC")).toBeDisabled();
    click("开空");
    expect(button("练习开空 BTC")).toBeDisabled();
    expect(mock.post).not.toHaveBeenCalled();
  });

  it.each(["spot", "futures", "options"] as const)("keeps a %s guest example read-only and account-free", async product => {
    useAuth.getState().logout();
    app(product);
    const example = within(await screen.findByRole("region", { name: "练习订单示例" }));
    expect(example.getByRole("textbox", { name: /示例数量/ })).toHaveAttribute("readonly");
    expect(example.queryByRole("button")).toBeNull();
    expect(example.getByRole("link", { name: "登录" })).toHaveAttribute("href", "/login");
    fireEvent.click(example.getByRole("link", { name: product === "spot" ? "卖出" : product === "futures" ? "开空" : "看跌" }));
    expect(mock.post).not.toHaveBeenCalled();
    expect(mock.get.mock.calls.map(([path]) => path)).not.toContain("/exchange/portfolio");
  });

  it("returns from guest login directly to the personal following list", async () => {
    useAuth.getState().logout();
    mock.get.mockImplementation(async (url: string) => ({
      data: url.endsWith("/following") ? [] : url.endsWith("/leaders") ? {
        initial: "10000", fee: "0.001", leaders: [], start: 0, end: 1814400, interval: 14400,
      } : url.endsWith("/markets") ? market : account,
    }));
    app("spot", "/copy-trading?tab=mine");
    await screen.findByRole("heading", { name: "登录" });
    mock.post.mockResolvedValueOnce({ data: { access_token: "demo" } });
    fireEvent.change(screen.getByLabelText("邮箱"), { target: { value: account.user.email } });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: "local-test-password" } });
    click("登录");
    expect(await screen.findByRole("button", { name: "我的跟单 (0)" })).toHaveAttribute("aria-pressed", "true");
  });

  it("follows and unfollows a demo trader without sending any orders", async () => {
    const ranking = {
      start: 0, end: 1814400, interval: 14400, initial: "10000", fee: "0.001",
      leaders: [{ id: "atlas", symbol: "BTCUSDT", template: "sma_cross", params: { fast: 5, slow: 15, quantity: 0.12 },
        equity: [10000, 9900], return_pct: -1, drawdown_pct: 1, trades: 2 }],
    };
    let follows: string[] = [];
    mock.get.mockImplementation(async (url: string) => ({
      data: url.endsWith("/following") ? follows : url.endsWith("/leaders") ? ranking :
        url.endsWith("/markets") ? market : account,
    }));
    mock.put.mockImplementation(async (_path: string, { enabled }: { enabled: boolean }) => {
      follows = enabled ? ["atlas"] : [];
      return { data: { enabled, id: "atlas" } };
    });
    app("spot", "/copy-trading");
    fireEvent.click(await screen.findByRole("button", { name: "关注 Atlas" }));
    await screen.findByRole("button", { name: "取消关注 Atlas" });
    expect(mock.put).toHaveBeenCalledWith("/exchange/following/atlas", { enabled: true }, expect.anything());
    click("我的跟单 (0)");
    expect(screen.getByText(/还没有使用练习金/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "取消关注 Atlas" })).toBeNull();
    click("我的关注 (1)");
    await waitFor(() => expect(button("取消关注 Atlas")).toBeEnabled());
    click("取消关注 Atlas");
    expect(await screen.findByText("你还没有关注演示交易员。")).toBeVisible();
    expect(mock.post).not.toHaveBeenCalled();
  });

  it("shows exact order references and both prices on a closed contract", async () => {
    const proto = HTMLDialogElement.prototype;
    const original = proto.showModal;
    proto.showModal = function () { this.open = true; };
    try {
      account = { ...wallet, history: { before: null, entries: [{
        id: "order-one", request_id: "close-one", sequence: 3, kind: "CLOSED", time: quotes.time, product: "futures",
        symbol: "BTCUSDT", side: "SHORT", quantity: "0.015", leverage: 10, entry_price: "50000.01", price: "50000.11",
        amount: "74.69", balance: "9999.39", fee: "0.30000066", collateral: "75.000015", realized_pnl: "-0.60150072",
      }] } };
      app("spot", "/wallet?tab=history");
      fireEvent.click(await screen.findByRole("button", { name: /合约平仓/ }));
      const modal = screen.getByRole("dialog");
      for (const value of ["50,000.01 USDT", "50,000.11 USDT", "0.30000066 USDT", "-0.60150072 USDT", "close-one", "order-one"])
        expect(within(modal).getByText(value)).toBeVisible();
      fireEvent(modal, new Event("close"));
      expect(screen.queryByRole("dialog")).toBeNull();
    } finally {
      proto.showModal = original;
    }
  });

  it("disables private queries for visitors and preserves the protected route on login", async () => {
    useAuth.getState().logout();
    app("spot", "/wallet?tab=history");
    expect(await screen.findByRole("heading", { name: "登录" })).toBeInTheDocument();
    expect(mock.get.mock.calls.map(([path]) => path)).not.toContain("/exchange/portfolio");
    mock.post.mockResolvedValueOnce({ data: { access_token: "signed-in" } });
    fireEvent.change(screen.getByLabelText("邮箱"), { target: { value: wallet.user.email } });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: "private-local-test" } });
    click("登录");
    expect(await screen.findByRole("heading", { name: "我的钱包" })).toBeInTheDocument();
    expect(button("资金流水")).toHaveAttribute("aria-pressed", "true");
  });
  it("prevents invalid orders and removes stale buy details when selling a holding", async () => {
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    enter("数量 BTC", "0.0000001");
    click("练习买入 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("位小数");
    expect(mock.post).not.toHaveBeenCalled();
    click("限价单");
    enter("委托价格 USDT", "20000");
    enter("数量 BTC", "0.1");
    fireEvent.click(screen.getByRole("link", { name: "卖出" }));
    await screen.findByRole("button", { name: "练习卖出 BTC" });
    expect(button("市价单")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("");
    click("100%");
    click("练习卖出 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toEqual({
      request_id: expect.any(String), product: "spot", side: "SELL", symbol: "BTCUSDT",
      quantity: "0.01", quoted_at: quotes.time, time_in_force: "IOC",
    });
  });
  it("retains the newest price, estimate and quoted time through a late refresh", async () => {
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    enter("数量 BTC", "0.01");
    const key = cache.getQueryCache().find({ exact: false, queryKey: ["exchange", "markets", "BTCUSDT", "1m"] })!.queryKey;
    const newest = { ...quotes, time: quotes.time + 8, revision: 12,
      markets: [{ ...quotes.markets[0], price: "51000", ask: "51001.25" }],
      detail: { ...quotes.detail!, book: { ...quotes.detail!.book,
        asks: [{ price: "51001.25", quantity: 1, total: 1 }] } },
    };
    act(() => { cache.setQueryData(key, newest); });
    await screen.findByText("51,001.25 USDT");
    await act(async () => { await cache.refetchQueries({ queryKey: key, exact: true }); });
    expect(cache.getQueryData(key)).toEqual(newest);
    expect(screen.getByText("51,001.25 USDT")).toBeVisible();
    expect(screen.getByText("510.5225125 USDT")).toBeVisible();
    click("练习买入 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({ quantity: "0.01", quoted_at: newest.time });
  });
  it("shows price improvement without replacing the submitted limit or bypassing the minimum", async () => {
    app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    click("限价单");
    enter("委托价格 USDT", "2000000");
    enter("数量 BTC", "0.000001");
    click("练习买入 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("至少为 1 USDT");
    expect(mock.post).not.toHaveBeenCalled();
    enter("数量 BTC", "0.01");
    expect(screen.getByText("50,001.25 USDT")).toBeVisible();
    expect(screen.getByText("500.5125125 USDT")).toBeVisible();
    click("练习买入 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({ quantity: "0.01", limit_price: "2000000", time_in_force: "GTC" });
  });
  it("rejects crossing Post Only, tracks queue opt-in and resets policy on switching kinds", async () => {
    app();
    const buy = await screen.findByRole("button", { name: "练习买入 BTC" });
    click("限价单");
    fireEvent.change(screen.getByRole("combobox", { name: "执行方式" }), { target: { value: "post_only" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "估算盘口排队" }));
    enter("数量 BTC", "0.01");
    enter("委托价格 USDT", "50001.25");
    fireEvent.click(buy);
    expect(screen.getByRole("alert")).toHaveTextContent("对手最优价");
    expect(mock.post).not.toHaveBeenCalled();
    enter("委托价格 USDT", "48000");
    fireEvent.click(buy);
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({
      limit_price: "48000", quantity: "0.01", time_in_force: "GTC", post_only: true, queue: true,
    });
    await waitFor(() => expect(buy).toBeEnabled());
    click("条件单");
    expect(screen.queryByRole("combobox", { name: "执行方式" })).toBeNull();
    click("市价单");
    expect(screen.getByRole("combobox", { name: "执行方式" })).toHaveValue("IOC");
    expect(screen.queryByRole("checkbox", { name: "估算盘口排队" })).toBeNull();
  });
  it("requires valid suborders and sends only the selected execution policy", async () => {
    app();
    const buy = await screen.findByRole("button", { name: "练习买入 BTC" });
    click("限价单");
    const mode = screen.getByRole("combobox", { name: "执行方式" });
    enter("数量 BTC", "0.01");
    enter("委托价格 USDT", "20000");
    fireEvent.change(mode, { target: { value: "iceberg" } });
    enter("每笔展示量 BTC", "0.00009");
    fireEvent.click(buy);
    expect(screen.getByRole("alert")).toHaveTextContent("100 笔");
    enter("每笔展示量 BTC", "0.01");
    expect(screen.getByRole("alert")).toHaveTextContent("小于总量");
    enter("每笔展示量 BTC", "0.002");
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.change(mode, { target: { value: "twap" } });
    enter("拆分笔数", "101");
    fireEvent.click(buy);
    expect(screen.getByRole("alert")).toHaveTextContent("均须为整数");
    enter("拆分笔数", "10");
    enter("释放间隔 秒", "1");
    expect(screen.getByRole("alert")).toHaveTextContent("均须为整数");
    enter("释放间隔 秒", "15");
    enter("数量 BTC", "0.0001");
    expect(screen.getByRole("alert")).toHaveTextContent("每笔买入");
    expect(mock.post).not.toHaveBeenCalled();
    enter("数量 BTC", "0.01");
    fireEvent.click(buy);
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toEqual({
      request_id: expect.any(String), product: "spot", side: "BUY", symbol: "BTCUSDT",
      quoted_at: quotes.time, limit_price: "20000", quantity: "0.01",
      time_in_force: "GTC", twap_slices: 10, twap_interval: 15,
    });
  });
  it("uses private remaining depth for the book and FOK preview and separates simulated queue size", async () => {
    account = { ...wallet, source: quotes.source, matching: { BTCUSDT: {
      asks: { at: quotes.time, sizes: { "50001.25": "0.999999" } },
      queue: [{ id: "first", side: "BUY", price: "49000", visible: "0.02", ahead: "0", external: "0.07" }],
    } } };
    app();
    const buy = await screen.findByRole("button", { name: "练习买入 BTC" });
    const book = screen.getByText("已扣除本账户用量").closest("section")!;
    expect(book.querySelector(".ask-levels")).toHaveTextContent("0.000001");
    fireEvent.click(within(book).getByText("我的排队 · 1"));
    expect(within(book).getByText("练习市场排队量 · 0.07 BTC")).toBeVisible();
    expect(within(book).getByRole("link", { name: /买入/ })).toHaveAttribute("href", "/orders?order_id=first");
    fireEvent.change(screen.getByRole("combobox", { name: "执行方式" }), { target: { value: "FOK" } });
    enter("数量 BTC", "0.01");
    fireEvent.click(buy);
    expect(screen.getByRole("alert")).toHaveTextContent("不足以全部成交");
    expect(mock.post).not.toHaveBeenCalled();
  });
  it("submits market FOK explicitly, hides split controls and shows IOC cancellation", async () => {
    app();
    const buy = await screen.findByRole("button", { name: "练习买入 BTC" });
    fireEvent.change(screen.getByRole("combobox", { name: "执行方式" }), { target: { value: "FOK" } });
    expect(screen.queryByRole("option", { name: "冰山委托" })).toBeNull();
    enter("数量 BTC", "2");
    fireEvent.click(buy);
    expect(screen.getByRole("alert")).toHaveTextContent("不足以全部成交");
    enter("数量 BTC", "0.01");
    fireEvent.click(buy);
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({ time_in_force: "FOK", quantity: "0.01" });
    await waitFor(() => expect(buy).toBeEnabled());
    click("限价单");
    fireEvent.change(screen.getByRole("combobox", { name: "执行方式" }), { target: { value: "IOC" } });
    enter("委托价格 USDT", "50001.25");
    enter("数量 BTC", "0.02");
    mock.post.mockResolvedValueOnce({ data: { id: "filled", replayed: false, event: "BUY", execution: { remaining: "0.01", resting: false } } });
    fireEvent.click(buy);
    expect(await screen.findByText(/未成交已取消 0.01/)).toBeVisible();
    expect(mock.post.mock.calls[1][1]).toMatchObject({ time_in_force: "IOC", quantity: "0.02" });
  });
  it("verifies the original command after a lost response without ever repeating the POST", async () => {
    mock.post.mockRejectedValueOnce(new Error("connection lost"));
    const view = app();
    await screen.findByRole("button", { name: "练习买入 BTC" });
    click("限价单");
    enter("委托价格 USDT", "24000");
    enter("数量 BTC", "0.02");
    const first = button("练习买入 BTC");
    fireEvent.click(first);
    fireEvent.click(first);
    const recovery = await screen.findByRole("region", { name: "原请求核对" });
    expect(within(recovery).getByRole("status")).toBeVisible();
    expect(button("结果待核对")).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "数量 BTC" })).toHaveValue("");
    const id = mock.post.mock.calls[0][1].request_id;
    const record = "fd-exchange-pending-v2:" + wallet.user.id;
    expect(JSON.parse(localStorage.getItem(record)!)).toEqual({ owner: wallet.user.id, request_id: id, kind: "place" });
    view.unmount();
    market = { ...market, time: market.time + 20 };
    mock.get.mockImplementation(async (path: string) => ({
      data: path.endsWith("/commands/" + id) ? { owner_id: wallet.user.id, request_id: id,
        result: { event: "BUY", id: "filled", replayed: true } } :
        path.endsWith("/markets") ? market : path.endsWith("/discipline") ? limits : account,
    }));
    app();
    await screen.findByText("已核实原记录");
    expect(mock.post).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(record)).toBeNull();
    await waitFor(() => expect(screen.queryByRole("region", { name: "原请求核对" })).not.toBeInTheDocument());
  });
  it("blocks a new order when the market closes but allows a sale", async () => {
    market = { ...quotes, markets: [{ ...quotes.markets[0], open: false }] };
    app();
    expect(await screen.findByRole("button", { name: "练习买入 BTC" })).toBeDisabled();
    click("卖出");
    await waitFor(() => expect(button("练习卖出 BTC")).toBeEnabled());
  });
  it("keeps simple entry on side change and requires a second action for high leverage", async () => {
    const original = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    try {
      app("futures");
      await screen.findByRole("button", { name: "简洁" });
      click("简洁");
      click("开空");
      expect(button("简洁")).toHaveAttribute("aria-pressed", "true");
      expect(screen.queryByRole("button", { name: "限价单" })).toBeNull();
      enter("保证金 USDT", "20");
      click("专业");
      click("按数量");
      fireEvent.change(screen.getByRole("combobox", { name: "逐仓杠杆" }), { target: { value: "100" } });
      enter("数量 BTC", "0.01");
      click("预览练习订单");
      expect(screen.getByRole("dialog")).toHaveTextContent("高杠杆");
      expect(screen.getByRole("dialog")).toHaveTextContent("100× · 逐仓 · 双向");
      expect(screen.getByRole("dialog")).toHaveTextContent("预计手续费");
      expect(mock.post).not.toHaveBeenCalled();
      click("确认练习下单");
      await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
      expect(mock.post.mock.calls[0][1]).toMatchObject({ product: "futures", side: "SHORT", leverage: 100 });
    } finally { HTMLDialogElement.prototype.showModal = original; }
  });
  it.each([5, 100])("keeps a margin preview visible on ticks and reprices high leverage (%i×)", async leverage => {
    const original = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    try {
      app("futures");
      fireEvent.click(await screen.findByRole("button", { name: "简洁" }));
      fireEvent.change(screen.getByRole("combobox", { name: "逐仓杠杆" }), { target: { value: String(leverage) } });
      enter("保证金 USDT", "20");
      click("预览练习订单");
      const first = within(screen.getByRole("dialog")).getByText("数量").nextElementSibling!.textContent;
      const key = cache.getQueryCache().find({ exact: false, queryKey: ["exchange", "markets", "BTCUSDT", "1m"] })!.queryKey;
      market = { ...quotes, time: quotes.time + 2, revision: 12,
        markets: [{ ...quotes.markets[0], price: "51000", ask: "51001.25", bid: "50998.75" }],
        detail: { ...quotes.detail!, book: { ...quotes.detail!.book,
          asks: [{ price: "51001.25", quantity: 1, total: 1 }] } },
      };
      act(() => { cache.setQueryData(key, market); });
      await screen.findByText("51,001.25 USDT");
      expect(screen.getByRole("dialog")).toHaveTextContent(first!);
      if (leverage === 100) {
        expect(screen.queryByRole("button", { name: "确认练习下单" })).toBeNull();
        click("行情已变动，重新预览");
      }
      const reviewed = within(screen.getByRole("dialog")).getByText("数量").nextElementSibling!.textContent;
      expect(reviewed === first).toBe(leverage === 5);
      expect(mock.post).not.toHaveBeenCalled();
      click("确认练习下单");
      await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
      expect(mock.post.mock.calls[0][1]).toMatchObject({ quantity: reviewed, leverage,
        quoted_at: leverage === 100 ? market.time : quotes.time });
    } finally { HTMLDialogElement.prototype.showModal = original; }
  });
  it("passes selected contract leverage and direction to the paper-only API", async () => {
    market = { ...quotes, detail: {
      ...quotes.detail!, liquidation: { LONG: { 5: "40201.25" }, SHORT: { 10: "54725.35" } },
    } };
    app("futures");
    await screen.findByRole("button", { name: "练习开多 BTC" });
    expect(screen.getByText("40,201.25 USDT")).toBeVisible();
    click("开空");
    fireEvent.change(screen.getByRole("combobox", { name: "逐仓杠杆" }), { target: { value: "10" } });
    expect(await screen.findByText("54,725.35 USDT")).toBeVisible();
    enter("数量 BTC", "0.015");
    click("练习开空 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][0]).toBe("/exchange/orders");
    expect(mock.post.mock.calls[0][1]).toMatchObject({ product: "futures", side: "SHORT", quantity: "0.015", leverage: 10 });
  });
  it("constrains premium spending and previews an expiry scenario without placing it", async () => {
    app("options");
    await screen.findByRole("button", { name: "练习看涨 BTC" });
    click("按权利金");
    enter("权利金预算 USDT", "50");
    expect(screen.getByText("50,050.00 USDT")).toBeVisible();
    fireEvent.click(screen.getByText(/试算到期损益/));
    enter("假设结算价 USDT", "50030");
    expect(screen.getByText("-20 USDT")).toBeVisible();
    expect(mock.post).not.toHaveBeenCalled();
    click("练习看涨 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({ product: "options", quantity: "1", max_premium: "50" });
  });
  it("limits the strike offset to 100 ticks and sends the selected expiry", async () => {
    app("options");
    await screen.findByRole("button", { name: "练习看涨 BTC" });
    click("看跌");
    click("行权价偏移");
    click("1m");
    const offset = screen.getByRole("textbox", { name: /偏移点数/ });
    fireEvent.change(offset, { target: { value: "101" } });
    enter("数量 BTC", "0.05");
    click("练习看跌 BTC");
    expect(within(screen.getByRole("alert")).getByText(/100/)).toBeVisible();
    expect(mock.post).not.toHaveBeenCalled();
    fireEvent.change(offset, { target: { value: "36" } });
    click("练习看跌 BTC");
    await waitFor(() => expect(mock.post).toHaveBeenCalledTimes(1));
    expect(mock.post.mock.calls[0][1]).toMatchObject({
      product: "options", side: "PUT", duration: 60, offset_ticks: 36, quoted_at: quotes.time,
    });
  });
});
