import { useState, type ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { onlineManager, QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { useAuth } from "../store/auth";
import { useSessionMutation } from "./sessionMutation";
import { NewMessage } from "./Navigation";
import { ExchangeProvider, latestMarket, useExchange } from "./data";
import { AssetActions } from "./AssetActions";
import { canReplace, useLocalOrderActions } from "./LocalOrderActions";
import { PositionDialog, type PositionAction } from "./Protection";
import { btc, quotes, wallet } from "./fixtures.testdata";
import Activities from "./Activities";
import type { Portfolio } from "./types";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const account: Portfolio = { ...wallet, sequence: 4, active: [{
  id: "position", product: "futures", symbol: btc.symbol, status: "ACTIVE", side: "LONG",
  mark: btc.price, entry_price: btc.price, quantity: "0.2", leverage: 5, collateral: "2000",
  created_at: quotes.time, fee: "4", liquidation_price: null, strike: null,
  limit_price: null, expires_at: null, unrealized_pnl: "0",
}] };
const owner = account.user.id;
const { showModal, close } = HTMLDialogElement.prototype;
let client: QueryClient;
let socket: { onmessage?: (event: { data: string }) => void; onclose?: (event: { code: number }) => void };

function Form({ initial }: { initial: PositionAction | "deposit" }) {
  const { portfolio, snapshot, busy, stale, streaming } = useExchange();
  const [open, setOpen] = useState(true);
  if (!portfolio || !snapshot) return null;
  return <>
    <output>{[snapshot.time, snapshot.revision, streaming, stale, busy].join("/")}</output>
    {initial === "deposit" ? <AssetActions wallet={portfolio} />
      : open && <PositionDialog id="position" initial={initial} close={() => setOpen(false)} />}
  </>;
}

function mount(children: ReactNode) {
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/trade/BTCUSDT"]}
    future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ExchangeProvider>{children}</ExchangeProvider>
  </MemoryRouter></QueryClientProvider>);
}

beforeEach(() => {
  localStorage.clear();
  useAuth.getState().setToken("A");
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal("WebSocket", class {
    onmessage = undefined;
    constructor() { socket = this; }
    close() {}
  });
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event("close")); };
  api.post.mockReset();
  api.get.mockClear();
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/portfolio")) return { data: account };
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portal")) return { data: { activities: [], announcements: [],
      settings: { enrollment_open: true, claims_open: true } } };
    if (path.endsWith("/contest")) return { data: { week: 42, end: quotes.time, participants: 0, leaders: [] } };
    if (path.endsWith("/community")) return { data: { tasks: [] } };
    return { data: { owner_id: owner, request_id: path.split("/").at(-1),
      result: { event: "DEPOSIT", replayed: true, id: "committed" } } };
  });
});
afterEach(() => {
  cleanup();
  client.clear();
  onlineManager.setOnline(true);
  useAuth.getState().logout();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Object.assign(HTMLDialogElement.prototype, { showModal, close });
});

it("backs off on a replica while HTTP initializes the first wallet", async () => {
  vi.useFakeTimers();
  try {
    mount(<Form initial="close" />);
    for (const wait of [1_000, 2_000, 4_000]) {
      const previous = socket;
      act(() => previous.onclose!({ code: 1013 }));
      await act(async () => { await vi.advanceTimersByTimeAsync(wait - 1); });
      expect(socket).toBe(previous);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(socket).not.toBe(previous);
    }
    expect(api.get.mock.calls.filter(([path]) => path.endsWith("/portfolio")).length).toBeGreaterThan(1);
    expect(api.post).not.toHaveBeenCalled();
  } finally {
    cleanup();
    vi.useRealTimers();
  }
});

it("continues polling after a private stream quota refusal without a reconnect loop", async () => {
  vi.useFakeTimers();
  try {
    mount(<Form initial="close" />);
    const first = socket;
    act(() => first.onclose!({ code: 4429 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(29_999); });
    expect(socket).toBe(first);
    expect(api.get.mock.calls.filter(([path]) => path.endsWith("/portfolio")).length).toBeGreaterThan(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(socket).not.toBe(first);
    expect(api.post).not.toHaveBeenCalled();
  } finally {
    cleanup();
    vi.useRealTimers();
  }
});

it("suggests the latest confirmed credit and previews both balances without posting", () => {
  mount(<AssetActions wallet={{ ...wallet, funding_account: "250", history: { before: null, entries: [
    { kind: "DEPOSIT", sequence: 2, time: wallet.time, amount: "0", balance: "9200", funding_change: "125.50" },
  ] } }} />);
  fireEvent.click(screen.getByText("划入交易账户"));
  expect(screen.getByDisplayValue("125.5")).toBeTruthy();
  expect(screen.getByText("124.5 USDT")).toBeTruthy();
  expect(screen.getByText("9,325.5 USDT")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("切换划转方向"));
  expect(screen.getByDisplayValue("")).toBeTruthy();
  expect(api.post).not.toHaveBeenCalled();
});

it("routes from the reset dialog to positions and blocks reset while invested", () => {
  mount(<AssetActions wallet={wallet} />);
  fireEvent.click(screen.getByText("重置账户额度"));
  expect(screen.getByRole("link", { name: /持仓/ }).getAttribute("href")).toBe("/wallet?tab=holdings");
  fireEvent.change(screen.getByPlaceholderText("RESET"), { target: { value: "RESET" } });
  expect((screen.getByText("确认重置") as HTMLButtonElement).disabled).toBe(true);
  expect(api.post).not.toHaveBeenCalled();
});

it("previews the account grant on reset even when the public market advertises the default", async () => {
  mount(<AssetActions wallet={{ ...wallet, grant: "17500", holdings: [] }} />);
  fireEvent.click(await screen.findByText("重置账户额度"));
  expect(screen.getByRole("dialog")).toHaveTextContent("17,500 USDT");
  expect(screen.getByRole("dialog")).not.toHaveTextContent("10,000 USDT");
  expect(api.post).not.toHaveBeenCalled();
});

it.each(["deposit", "close", "margin"] as const)("retires a %s form after a lost response", async initial => {
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 408 } });
  mount(<Form initial={initial} />);
  if (initial === "deposit") fireEvent.click(await screen.findByText("增加账户额度"));
  fireEvent.change(await screen.findByRole("textbox"), { target: { value: initial === "close" ? "0.1" : "10" } });
  fireEvent.click(screen.getByRole("button", { name: /^确认/ }));
  await screen.findByText("已核实原记录");
  const id = api.post.mock.calls[0][1].request_id;
  expect(api.get).toHaveBeenCalledWith("/exchange/commands/" + id, expect.anything());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  if (initial === "deposit") {
    fireEvent.click(screen.getByText("增加账户额度"));
    expect(screen.getByRole("textbox")).toHaveValue("");
    expect(screen.getByRole("button", { name: /^确认/ })).toBeDisabled();
  }
  expect(api.post).toHaveBeenCalledTimes(1);
});

it.each([false, true])("waits for the confirmed ledger before the next action (replayed %s)", async replayed => {
  const result = { id: "position", sequence: 5, event: "PARTIAL_CLOSE", replayed };
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string) => path.includes("/commands/")
    ? { data: { owner_id: owner, request_id: path.split("/").at(-1), result } } : get(path));
  if (replayed) api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 408 } });
  else api.post.mockResolvedValueOnce({ data: result });
  mount(<Form initial="close" />);
  fireEvent.click(await screen.findByText("50%"));
  fireEvent.click(screen.getByText("确认平仓"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(api.get.mock.calls.filter(([path]) => path.endsWith("/portfolio")).length).toBeGreaterThan(1));
  await waitFor(() => expect(client.isFetching()).toBe(0));
  const update = (sequence: number) => act(() => socket.onmessage!({ data: JSON.stringify({
    market: { ...quotes, revision: 10 }, account: { ...account, sequence, time: account.time + 1 },
  }) }));
  update(4);
  await screen.findByText(quotes.time + "/10/true/false/true");
  update(5);
  await screen.findByText(quotes.time + "/10/true/false/false");
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("tracks a changed position until the user types their own close quantity", async () => {
  mount(<Form initial="close" />);
  const quantity = await screen.findByRole("textbox");
  const refresh = (sequence: number, size: string) => act(() => socket.onmessage!({
    data: JSON.stringify({ market: quotes, account: { ...account, sequence, active: [{ ...account.active[0], quantity: size }] } }),
  }));
  refresh(5, "0.1");
  await waitFor(() => expect(quantity).toHaveValue("0.1"));
  fireEvent.change(quantity, { target: { value: "0.02" } });
  refresh(6, "0.05");
  await screen.findByText("0.03 BTC");
  expect(quantity).toHaveValue("0.02");
});

it("keeps a definitively rejected form editable", async () => {
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 400 } });
  mount(<Form initial="deposit" />);
  fireEvent.click(await screen.findByText("增加账户额度"));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "10" } });
  const submit = screen.getByRole("button", { name: /^确认/ });
  fireEvent.click(submit);
  await waitFor(() => expect(screen.getAllByRole("alert").length).toBeGreaterThan(0));
  expect(submit).toBeEnabled();
  expect(screen.getByRole("textbox")).toHaveValue("10");
});

it("never promotes a cached, wrong-interval or previous-account frame to a new ticket", async () => {
  function Switch() {
    const go = useNavigate();
    const { resetBook, snapshot, stale } = useExchange();
    return <>
      <button onClick={() => go("/trade/ETHUSDT")}>ETH</button>
      <button onClick={() => go("/trade/BTCUSDT")}>BTC</button>
      <button onClick={resetBook}>Account</button>
      <output>{stale || !snapshot ? "waiting" : snapshot.detail!.symbol + "/" + snapshot.time}</output>
    </>;
  }
  api.get.mockImplementation(async (url: string) => url.endsWith("/markets")
    ? new Promise(() => {}) : { data: account });
  type Socket = typeof socket;
  const push = (ws: Socket, symbol: string, time: number, timeframe = "1m") => act(() => ws.onmessage!({
    data: JSON.stringify({ account, market: { ...quotes, time, markets: [{ ...btc, symbol }],
      detail: { ...quotes.detail, symbol, timeframe } } }),
  }));
  mount(<Switch />);
  const first = socket;
  push(first, btc.symbol, 100);
  await screen.findByText("BTCUSDT/100");
  fireEvent.click(screen.getByText("ETH"));
  await waitFor(() => expect(socket).not.toBe(first));
  const second = socket;
  push(first, btc.symbol, 999);
  push(second, "ETHUSDT", 101, "5m");
  expect(screen.getByText("waiting")).toBeVisible();
  push(second, "ETHUSDT", 102);
  await screen.findByText("ETHUSDT/102");
  fireEvent.click(screen.getByText("BTC"));
  await waitFor(() => expect(socket).not.toBe(second));
  const returned = socket;
  expect(screen.getByText("waiting")).toBeVisible();
  push(returned, btc.symbol, 103);
  await screen.findByText("BTCUSDT/103");
  fireEvent.click(screen.getByText("Account"));
  await waitFor(() => expect(socket).not.toBe(returned));
  push(returned, btc.symbol, 1000);
  expect(screen.getByText("waiting")).toBeVisible();
  push(socket, btc.symbol, 104);
  await screen.findByText("BTCUSDT/104");
});

it.each([[100, 9], [108, 1]])("ignores late HTTP time %i revision %i after a newer push", async (time, revision) => {
  let resolve!: (value: unknown) => void;
  const delayed = new Promise(r => { resolve = r; });
  api.get.mockImplementation(async (url: string) => url.endsWith("/markets") ? delayed : { data: account });
  mount(<Form initial="deposit" />);
  await waitFor(() => expect(socket.onmessage).toBeDefined());
  const push = (time: number, revision: number) => act(() => socket.onmessage!({
    data: JSON.stringify({ market: { ...quotes, time, revision }, account }),
  }));
  push(108, 2);
  await screen.findByText("108/2/true/false/false");
  await act(async () => resolve({ data: { ...quotes, time, revision } }));
  await waitFor(() => expect(client.isFetching()).toBe(0));
  push(107, 3);
  expect(screen.getByText("108/2/true/false/false")).toBeVisible();
  push(110, 3);
  await screen.findByText("110/3/true/false/false");
});

it("keeps the pushed book while cancelling a suspended poll and refreshing in the foreground", async () => {
  let resume!: (value: unknown) => void;
  const response = new Promise(r => { resume = r; });
  api.get.mockImplementation(async (url: string) => url.endsWith("/markets") ? response : { data: account });
  mount(<Form initial="deposit" />);
  await waitFor(() => expect(socket.onmessage).toBeDefined());
  act(() => socket.onmessage!({ data: JSON.stringify({ market: { ...quotes, time: 120, revision: 7 }, account }) }));
  await screen.findByText("120/7/true/false/false");
  act(() => window.dispatchEvent(new Event("online")));
  await waitFor(() => expect(api.get.mock.calls.filter(([path]) => path.endsWith("/markets"))).toHaveLength(2));
  await act(async () => resume({ data: { ...quotes, time: 119, revision: 6 } }));
  await waitFor(() => expect(client.isFetching()).toBe(0));
  await screen.findByText("120/7/false/false/false");
});

it("does not compare timestamps across symbols, intervals or sources", () => {
  const first = { ...quotes, time: 120, revision: 7 };
  for (const next of [
    { ...quotes, time: 110, detail: { ...quotes.detail, symbol: "ETHUSDT" } },
    { ...quotes, time: 110, detail: { ...quotes.detail, timeframe: "5m" } },
    { ...quotes, time: 110, source: "recorded" },
  ]) expect(latestMarket(first, next)).toEqual(next);
});

it("never replays a paused contest write after sign-out and a switch of owner", async () => {
  const view = mount(<Activities />);
  const submit = await screen.findByText("报名参赛");
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  onlineManager.setOnline(false);
  fireEvent.click(submit);
  await screen.findByRole("alert");
  expect(client.getMutationCache().getAll().some(m => m.state.isPaused)).toBe(false);
  view.unmount();
  client.removeQueries();
  useAuth.getState().setToken("B");
  onlineManager.setOnline(true);
  await client.resumePausedMutations();
  expect(api.post).not.toHaveBeenCalled();
});

it("retains the submitting session even if the observer rerenders before dispatch", async () => {
  let resume!: () => void;
  const waiting = new Promise<void>(resolve => { resume = resolve; });
  const started = vi.fn();
  const settled = vi.fn();
  function TestButton() {
    const write = useSessionMutation<void, void>({
      onMutate: async () => { started(); await waiting; },
      mutationFn: () => api.post("/fixture"), onSettled: settled,
    });
    return <button onClick={() => write.mutate()}>Submit</button>;
  }
  mount(<TestButton />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(started).toHaveBeenCalledOnce());
  act(() => useAuth.getState().setToken("B"));
  await act(async () => resume());
  expect(api.post).not.toHaveBeenCalled();
  expect(settled).not.toHaveBeenCalled();
});

it("does not queue USB-forwarded writes behind external connectivity", async () => {
  vi.stubGlobal("fdPaperDevice", {});
  const view = mount(<Activities />);
  const submit = await screen.findByText("报名参赛");
  onlineManager.setOnline(false);
  fireEvent.click(submit);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  view.unmount();
  useAuth.getState().setToken("B");
  onlineManager.setOnline(true);
  await client.resumePausedMutations();
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("cancels a suspended inbox read even when messages arrived without a new wallet sequence", async () => {
  const queryKey = ["exchange", "portfolio", "messages", owner, 7];
  let late!: (result: string) => void;
  let cancelled = false;
  const queryFn = vi.fn().mockResolvedValueOnce("before")
    .mockImplementationOnce(({ signal }: { signal: AbortSignal }) => new Promise<string>(resolve => {
      signal.addEventListener("abort", () => { cancelled = true; });
      late = resolve;
    })).mockResolvedValue("fresh");
  function Inbox() {
    const { awaiting } = useExchange();
    const query = useQuery({ queryKey, queryFn, staleTime: Infinity });
    return <output>{awaiting(queryKey) ? "waiting" : String(query.data)}</output>;
  }
  mount(<Inbox />);
  await screen.findByText("before");
  act(() => { void client.refetchQueries({ queryKey }); });
  fireEvent(window, new Event("pagehide"));
  fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
  await screen.findByText("fresh");
  expect(cancelled).toBe(true);
  await act(async () => late("suspended"));
  expect(client.getQueryData(queryKey)).toBe("fresh");
  expect(api.post).not.toHaveBeenCalled();
});

it("requires fresh account and market reads on resume even if the device clock moves backwards", async () => {
  const clock = vi.spyOn(Date, "now").mockReturnValue(1234567890123);
  function Status() {
    const { stale, unavailable } = useExchange();
    return <output>{String(stale)} / {String(unavailable)}</output>;
  }
  mount(<Status />);
  await screen.findByText("false / false");
  let priced!: () => void, synchronized!: () => void;
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/markets")) await new Promise<void>(resolve => { priced = resolve; });
    else await new Promise<void>(resolve => { synchronized = resolve; });
    return { data: path.endsWith("/markets") ? quotes : account };
  });
  clock.mockReturnValue(1234567889123);
  fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
  await screen.findByText("true / true");
  await act(async () => priced());
  await screen.findByText("false / true");
  await act(async () => synchronized());
  await screen.findByText("false / false");
  expect(api.post).not.toHaveBeenCalled();
});

it.each([0, 1])("rechecks a background Android arrival before showing a banner (unread %s)", async unread => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const arrival = { id: 17, kind: "LIQUIDATION_RISK", symbol: "ETHUSDT" };
  const initial = { ...account, inbox: { unread: 0, latest_id: 16, alerts: 0, arrival: null } };
  api.get.mockImplementation(async (url: string) => ({ data: url.endsWith("/markets") ? quotes : initial }));
  function Inbox() {
    const { portfolio, walletFailed } = useExchange();
    return <><NewMessage /><output>{[portfolio?.inbox?.latest_id, portfolio?.inbox?.unread, walletFailed].join("/")}</output></>;
  }
  mount(<Inbox />);
  await screen.findByText("16/0/false");
  hidden.mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  act(() => socket.onmessage!({ data: JSON.stringify({ market: quotes, account: {
    ...account, time: account.time + 1, inbox: { unread: 1, latest_id: 17, alerts: 0, arrival },
  } }) }));
  await screen.findByText("17/1/false");
  expect(postMessage).not.toHaveBeenCalled();
  let finish!: () => void;
  api.get.mockImplementation(async (url: string) => {
    if (url.endsWith("/markets")) return { data: quotes };
    await new Promise<void>(resolve => { finish = resolve; });
    return { data: { ...initial, time: account.time + 2, inbox: { ...initial.inbox, latest_id: 17, unread,
      arrival: unread ? arrival : null } } };
  });
  hidden.mockReturnValue(false);
  fireEvent(document, new Event("visibilitychange"));
  await screen.findByText("17/1/true");
  expect(postMessage).not.toHaveBeenCalled();
  const banner = () => screen.queryByText(/ETHUSDT · 接近强平价/);
  expect(banner()).toBeNull();
  const timers = vi.spyOn(window, "setTimeout");
  await act(async () => finish());
  await screen.findByText(`17/${unread}/false`);
  if (unread) {
    expect(banner()).toBeVisible();
    const expiry = timers.mock.calls.find(([, delay]) => delay === 5200);
    expect(expiry).toBeDefined();
    act(() => (expiry![0] as () => void)());
  }
  expect(banner()).toBeNull();
  expect(postMessage).toHaveBeenCalledTimes(unread);
});

const limit: Portfolio["active"][number] = {
  ...account.active[0], id: "resting", replaceable: true, status: "PENDING", product: "spot", side: "BUY",
  quantity: "0.00100000", limit_price: "40500.000000000000",
  plan: { time_in_force: "GTC", post_only: true, queue: true, queue_ahead: "0.001" },
};

it("only edits regular local GTC limits, including queued remainders", () => {
  expect(canReplace(limit)).toBe(true);
  expect(canReplace({ ...limit, plan: undefined, side: "SELL" })).toBe(true);
  for (const order of [account.active[0], { ...limit, limit_price: null }, { ...limit, product: "futures" as const },
    { ...limit, status: "ACTIVE" as const }]) expect(canReplace(order)).toBe(false);
  expect(canReplace({ ...limit, replaceable: false })).toBe(false);
  expect(canReplace({ ...limit, replaceable: undefined })).toBe(false);
});

function RestingOrder() {
  const { buttons, editor } = useLocalOrderActions();
  return <>{buttons(limit.id)}{editor}</>;
}

async function restingButton(order = limit, quote = btc) {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string) => path.endsWith("/portfolio")
    ? { data: { ...account, active: [order] } }
    : path.endsWith("/markets") ? { data: { ...quotes, markets: [quote] } } : get(path));
  mount(<RestingOrder />);
  return screen.findByRole("button", { name: "改单" });
}

it("shows reusable funds, fees and the net increase, focusing the non-submitting preview", async () => {
  fireEvent.click(await restingButton({ ...limit, collateral: "20.02000000", limit_price: "20000" }));
  fireEvent.change(screen.getByLabelText(/新限价/), { target: { value: "22000" } });
  fireEvent.change(screen.getByLabelText(/新剩余量/), { target: { value: "0.002" } });
  fireEvent.click(screen.getByText("预览改单"));
  expect(screen.getByText("核对改单")).toHaveFocus();
  expect(screen.getByText("20.02 USDT")).toBeVisible();
  expect(screen.getByText("0.044 USDT")).toBeVisible();
  expect(screen.getByText("44.044 USDT")).toBeVisible();
  expect(screen.getByText("24.024 USDT")).toBeVisible();
  fireEvent.click(screen.getByText("返回修改"));
  expect(screen.getByLabelText(/新限价/)).toHaveFocus();
  fireEvent.change(screen.getByLabelText(/新剩余量/), { target: { value: "1" } });
  expect(screen.getByText("预览改单")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it("credits only the unfilled quantity against a replacement sell", async () => {
  fireEvent.click(await restingButton({ ...limit, side: "SELL", limit_price: "53000", quantity: "0.002",
    plan: { original_quantity: "0.003", post_only: true } }));
  const quantity = screen.getByLabelText(/新剩余量/);
  fireEvent.change(quantity, { target: { value: "0.013" } });
  expect(screen.getByText("预览改单")).toBeDisabled();
  fireEvent.change(quantity, { target: { value: "0.012" } });
  fireEvent.click(screen.getByText("预览改单"));
  expect(screen.getByText("0.002 BTC")).toBeVisible();
  expect(screen.getByText("0.01 BTC")).toBeVisible();
  expect(screen.getByText("确认修改委托")).toBeEnabled();
});

it("tests the amended minimum at the ask while displaying the full limit notional", async () => {
  const quote = { ...btc, ask: "100", bid: "99", price: "99.5" };
  fireEvent.click(await restingButton({ ...limit, quantity: "2", limit_price: "95", plan: {} }, quote));
  const price = screen.getByLabelText(/新限价/);
  const size = screen.getByLabelText(/新剩余量/);
  const submit = screen.getByText("预览改单");
  fireEvent.change(price, { target: { value: "102" } });
  fireEvent.change(size, { target: { value: "0.0099" } });
  expect(screen.getByText("1.0098 USDT")).toBeVisible();
  expect(screen.getByText("0.99 USDT")).toBeVisible();
  expect(submit).toBeDisabled();
  fireEvent.change(size, { target: { value: "0.01" } });
  expect(submit).toBeEnabled();
  fireEvent.change(price, { target: { value: "98" } });
  expect(submit).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

it.each([
  { side: "BUY", source: undefined, allowed: false },
  { side: "SELL", source: undefined, allowed: true },
  { side: "SELL", source: "unavailable", allowed: false },
] as const)("respects session breaks on $side replacements with feed $source", async ({ side, source, allowed }) => {
  const edit = await restingButton({ ...limit, side, limit_price: "51000" }, { ...btc, open: false, source });
  if (allowed) {
    expect(edit).toBeEnabled();
    fireEvent.click(edit);
    fireEvent.change(screen.getByLabelText(/新剩余量/), { target: { value: "0.000001" } });
    fireEvent.click(screen.getByText("预览改单"));
    expect(screen.getByText("确认修改委托")).toBeEnabled();
  } else expect(edit).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

async function previewReplacement() {
  fireEvent.click(await restingButton());
  const price = screen.getByLabelText(/新限价/);
  expect(price).toHaveValue("40500");
  expect(screen.getByLabelText(/新剩余量/)).toHaveValue("0.001");
  const submit = screen.getByText("预览改单");
  expect(submit).toBeDisabled();
  for (const value of ["41000.555", "50002", "0", ""]) {
    fireEvent.change(price, { target: { value } });
    expect(submit).toBeDisabled();
  }
  fireEvent.change(price, { target: { value: "41000" } });
  fireEvent.click(submit);
  expect(api.post).not.toHaveBeenCalled();
  return screen.getByText("确认修改委托");
}

it("preserves the original remainder and requires another preview if a partial fill arrives", async () => {
  const confirm = await previewReplacement();
  act(() => socket.onmessage!({ data: JSON.stringify({ market: quotes,
    account: { ...account, sequence: 5, active: [{ ...limit, quantity: "0.0005" }] },
  }) }));
  await screen.findByText(/原单已变化/);
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("放弃修改"));
  fireEvent.click(screen.getByText("改单"));
  expect(screen.getByLabelText(/新剩余量/)).toHaveValue("0.0005");
});

it("recovers an ambiguous replacement by command id without cancelling or sending twice", async () => {
  const get = api.get.getMockImplementation()!;
  api.get.mockImplementation(async (path: string) => path.includes("/commands/") ? { data: {
    owner_id: owner, request_id: path.split("/").at(-1),
    result: { event: "HOLD", replayed: true, id: "new-limit", execution: { replaces_order_id: limit.id } },
  } } : get(path));
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 408 } });
  fireEvent.click(await previewReplacement());
  expect(await screen.findByRole("link", { name: "查看新单" })).toHaveAttribute("href", "/orders?order_id=new-limit");
  const id = api.post.mock.calls[0][1].request_id;
  expect(id).not.toBe(limit.id);
  expect(api.post).toHaveBeenCalledWith("/exchange/orders/resting/replace", {
    request_id: id, quoted_at: quotes.time, limit_price: "41000", quantity: "0.001",
    expected_quantity: limit.quantity, expected_limit_price: limit.limit_price,
  }, expect.anything());
  expect(api.get).toHaveBeenCalledWith("/exchange/commands/" + id, expect.anything());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});
