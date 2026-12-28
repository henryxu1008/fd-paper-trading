import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { latestAccount, ExchangeProvider, useExchange } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import { exclusive, reserve, release } from "./pendingCommand";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const owner = wallet.user.id;
const original = { owner, request_id: crypto.randomUUID(), kind: "place" as const };
const verified = { event: "BUY", replayed: true, id: crypto.randomUUID() };
const key = "fd-exchange-pending-v2:" + owner;
const path = "/exchange/commands/" + original.request_id;
let client: QueryClient;
let lookup: ReturnType<typeof vi.fn>;
function Example() {
  const { busy, unavailable, run } = useExchange();
  return <button disabled={busy || unavailable} onClick={() => void run({ action: "cancel", id: "order" })}>cancel</button>;
}
function page() {
  return render(<QueryClientProvider client={client}><MemoryRouter><ExchangeProvider><Example /></ExchangeProvider></MemoryRouter></QueryClientProvider>);
}
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  useAuth.getState().setToken("fixture");
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  lookup = vi.fn().mockResolvedValue({ owner_id: owner, request_id: original.request_id, result: null });
  api.get.mockImplementation(async (url: string) => ({ data: url === "/exchange/markets" ? quotes :
    url === "/exchange/portfolio" ? wallet : await lookup(url) }));
  api.post.mockReset();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  cleanup();
  client.clear();
  useAuth.getState().logout();
});

it("redacts legacy bodies, retains an inconclusive lookup and rechecks on explicit release", async () => {
  const old = "fd-exchange-pending-v1" + owner;
  sessionStorage.setItem(old, JSON.stringify({ ...original, kind: undefined, action: { action: "place", order: { quantity: "1" } } }));
  page();
  fireEvent.click(await screen.findByText("已核对流水"));
  expect(sessionStorage.getItem(old)).toBeNull();
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(original);
  expect(lookup).toHaveBeenCalledWith(path);
  expect(screen.getByText("cancel")).toBeDisabled();
  expect(screen.getByText(/请勿重复操作/)).toBeVisible();
  fireEvent.click(screen.getByText("确认解除"));
  await waitFor(() => expect(screen.getByText("cancel")).toBeEnabled());
  expect(lookup).toHaveBeenCalledTimes(2);
  expect(api.post).not.toHaveBeenCalled();
  expect(localStorage.getItem(key)).toBeNull();
});

it("will not accept another user's receipt or a different request, then clears only a verified result", async () => {
  reserve(original);
  lookup.mockResolvedValueOnce({ owner_id: "other", request_id: original.request_id, result: verified })
    .mockResolvedValueOnce({ owner_id: owner, request_id: crypto.randomUUID(), result: verified })
    .mockResolvedValueOnce({ owner_id: owner, request_id: original.request_id, result: verified });
  page();
  const check = await screen.findByText("核对原请求");
  await screen.findByText(/结果待核对，/);
  expect(screen.queryByText("已核对流水")).toBeNull();
  fireEvent.click(check);
  await waitFor(() => expect(lookup).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(check).toBeEnabled());
  expect(localStorage.getItem(key)).not.toBeNull();
  fireEvent.click(check);
  await screen.findByText("已核实原记录");
  expect(localStorage.getItem(key)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("retains new operations across late responses and synchronizes other tabs", async () => {
  page();
  const submit = screen.getByText("cancel");
  await waitFor(() => expect(submit).toBeEnabled());
  const newer = { ...original, request_id: crypto.randomUUID() };
  localStorage.setItem(key, JSON.stringify(newer));
  fireEvent(window, new Event("storage"));
  expect(await screen.findByText(newer.request_id)).toBeVisible();
  expect(submit).toBeDisabled();
  release(original);
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(newer);
  expect(reserve(original)).toBe(false);
  localStorage.removeItem(key);
  fireEvent(window, new Event("storage"));
  await waitFor(() => expect(submit).toBeEnabled());
  expect(api.post).not.toHaveBeenCalled();
});

it("blocks lockless submissions and still reads a saved receipt without changing its selector", async () => {
  vi.stubGlobal("navigator", { onLine: true });
  const send = vi.fn();
  expect(await exclusive(owner, send)).toBe(false);
  expect(send).not.toHaveBeenCalled();
  page();
  await screen.findByText(/已暂停模拟操作/);
  expect(screen.getByText("cancel")).toBeDisabled();
  lookup.mockResolvedValue({ owner_id: owner, request_id: original.request_id, result: verified });
  localStorage.setItem(key, JSON.stringify(original));
  fireEvent(window, new Event("storage"));
  expect(await screen.findByText("已核实原记录")).toBeVisible();
  expect(lookup).toHaveBeenCalledWith(path);
  expect(localStorage.getItem(key)).toBe(JSON.stringify(original));
  expect(api.post).not.toHaveBeenCalled();
});

it("never queues a stale action behind a competing Web Lock", async () => {
  const request = vi.fn((_id, _opts, work) => Promise.resolve(work(null)));
  vi.stubGlobal("navigator", { locks: { request } });
  const send = vi.fn();
  expect(await exclusive(owner, send)).toBe(false);
  expect(request).toHaveBeenCalledWith(key, { ifAvailable: true }, expect.any(Function));
  expect(send).not.toHaveBeenCalled();
});

it.each(["timeout", "truncated", "event only", "no replay status"])("retains a receipt after a %s response", async failure => {
  page();
  const submit = screen.getByText("cancel");
  await waitFor(() => expect(submit).toBeEnabled());
  if (failure === "timeout") api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 408 } });
  else if (failure === "event only") api.post.mockResolvedValueOnce({ data: { event: "BUY" } });
  else if (failure === "no replay status") api.post.mockResolvedValueOnce({ data: { event: "BUY", id: "paper" } });
  else api.post.mockResolvedValueOnce({ data: {} });
  fireEvent.click(submit);
  const id = (await screen.findByRole("region", { name: "原请求核对" })).querySelector("code")!.textContent;
  expect(id).toEqual(api.post.mock.calls[0][1].request_id);
  expect(submit).toBeDisabled();
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual({ owner, request_id: id, kind: "cancel" });
});

it("requires a durable selector before sending", async () => {
  page();
  const submit = screen.getByText("cancel");
  await waitFor(() => expect(submit).toBeEnabled());
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
  fireEvent.click(submit);
  await screen.findByText(/操作未发送/);
  expect(api.post).not.toHaveBeenCalled();
});

it("merges ledger and inbox revisions independently without crossing accounts", () => {
  const prefs = { revision: 3, categories: [], quiet_start: null, quiet_end: null };
  const earlier = { ...wallet, sequence: 1, inbox: { unread: 1, latest_id: 4, alerts: 0, preferences: prefs } };
  const later = { ...wallet, sequence: 2, inbox: { ...earlier.inbox, latest_id: 5, preferences: { ...prefs, revision: 2 } } };
  expect(latestAccount(earlier, later)).toEqual({ ...later, inbox: earlier.inbox });
  expect(latestAccount(later, earlier)).toEqual({ ...later, inbox: earlier.inbox });
  const other = { ...later, user: { ...wallet.user, id: "other" } };
  expect(latestAccount(earlier, other)).toEqual(other);
});

it("does not clear a selector from a final negative lookup interrupted by a page suspension", async () => {
  reserve(original);
  page();
  fireEvent.click(await screen.findByText("已核对流水"));
  let respond!: (record: unknown) => void;
  lookup.mockImplementationOnce(() => new Promise(resolve => { respond = resolve; }));
  fireEvent.click(screen.getByText("确认解除"));
  await waitFor(() => expect(lookup).toHaveBeenCalledTimes(2));
  fireEvent(window, new Event("pagehide"));
  respond({ owner_id: owner, request_id: original.request_id, result: null });
  await waitFor(() => expect(client.isFetching()).toBe(0));
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(original);
  lookup.mockResolvedValue({ owner_id: owner, request_id: original.request_id, result: verified });
  fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
  await screen.findByText("已核实原记录");
  expect(localStorage.getItem(key)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it("invalidates a manual release confirmation across a reconnect even with a frozen clock", async () => {
  vi.spyOn(Date, "now").mockReturnValue(1234567890123);
  reserve(original);
  page();
  fireEvent.click(await screen.findByText("已核对流水"));
  expect(screen.getByText("确认解除")).toBeVisible();
  fireEvent(window, new Event("offline"));
  await screen.findByText(/等待恢复连接/);
  fireEvent(window, new Event("online"));
  await screen.findByText("已核对流水");
  expect(screen.queryByText("确认解除")).toBeNull();
  expect(lookup).toHaveBeenCalledTimes(2);
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual(original);
  expect(api.post).not.toHaveBeenCalled();
});

it("discards a click still waiting for its Web Lock when a resume invalidates that view", async () => {
  page();
  const button = screen.getByText("cancel");
  await waitFor(() => expect(button).toBeEnabled());
  let grant!: () => void;
  const request = vi.fn((_id, _options, work) => new Promise(resolve => {
    grant = () => resolve(work({ mode: "exclusive" }));
  }));
  vi.stubGlobal("navigator", { onLine: true, locks: { request } });
  fireEvent.click(button);
  await waitFor(() => expect(request).toHaveBeenCalled());
  fireEvent(window, new Event("pagehide"));
  fireEvent(window, Object.assign(new Event("pageshow"), { persisted: true }));
  grant();
  await waitFor(() => expect(button).toBeEnabled());
  expect(api.post).not.toHaveBeenCalled();
  expect(localStorage.getItem(key)).toBeNull();
});
