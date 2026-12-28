import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { NotificationSettings } from "./NotificationSettings";
import { NewMessage } from "./Navigation";
import type { Arrival, NotificationPreferences } from "./types";

const api = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const refresh = vi.fn();
let portfolio: ReturnType<typeof snapshot>;
vi.mock("./data", () => ({ useExchange: () => ({ portfolio, walletFailed: false, hidden: document.hidden, refresh }) }));
function snapshot(latest_id: number, id: number | null) {
  const arrival: Arrival | null = id ? { id, kind: "LIQUIDATION_RISK", symbol: "ETHUSDT" } : null;
  return { user: { id: "a" }, inbox: { latest_id, unread: 2, arrival } };
}

const settings: NotificationPreferences = { revision: 3, categories: ["risk", "option"], quiet_start: null, quiet_end: null };
beforeEach(() => {
  useAuth.getState().setToken("local-fixture");
  portfolio = snapshot(10, 10);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
  localStorage.clear();
  useAuth.getState().logout();
});

it("validates quiet hours and saves filters independently of permission", async () => {
  const prompt = vi.fn();
  vi.stubGlobal("Notification", { requestPermission: prompt });
  const updated = { ...settings, quiet_start: 1320, quiet_end: 420, categories: ["risk"] };
  api.put.mockResolvedValueOnce({ data: { ...updated, revision: 4 } });
  render(<NotificationSettings owner="a" preferences={settings} />);
  fireEvent.click(screen.getByLabelText("免打扰时段（UTC）"));
  fireEvent.click(screen.getByLabelText("期权"));
  const save = screen.getByRole("button", { name: "保存通知偏好" });
  fireEvent.change(screen.getByLabelText("结束时间"), { target: { value: "22:00" } });
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText("结束时间"), { target: { value: "07:00" } });
  fireEvent.click(save);
  fireEvent.click(save);
  await screen.findByText("通知偏好已保存");
  expect(api.put).toHaveBeenCalledOnce();
  expect(api.put).toHaveBeenCalledWith("/exchange/messages/preferences", { ...updated, owner: "a" }, expect.anything());
  expect(prompt).not.toHaveBeenCalled();
});

it("will not silently replace another device's version", async () => {
  api.put.mockRejectedValueOnce({ response: { data: { error: { code: "preferences_changed" } } } });
  const view = render(<NotificationSettings owner="a" preferences={settings} />);
  fireEvent.click(screen.getByLabelText("成交"));
  fireEvent.click(screen.getByRole("button", { name: "保存通知偏好" }));
  await screen.findByRole("alert");
  expect(screen.getByLabelText("成交")).toBeChecked();
  view.rerender(<NotificationSettings owner="a" preferences={{ ...settings, revision: 4, categories: [] }} />);
  fireEvent.click(screen.getByRole("button", { name: "加载最新偏好" }));
  expect(screen.getByLabelText("风险")).not.toBeChecked();
  expect(screen.getByLabelText("成交")).not.toBeChecked();
  expect(api.put).toHaveBeenCalledOnce();
});

it.each([
  [375, "/messages?symbol=BTCUSDT", true], [375, "/messages?symbol=BTCUSDT&tab=inbox", false],
  [375, "/messages", false], [1280, "/messages?symbol=BTCUSDT", false], [1280, "/messages", false],
] as const)("notifies only when the feed is hidden (%i, %s)", (width, path, expected) => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(max-width: 760px)" && width <= 760 }));
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  const node = () => <MemoryRouter initialEntries={[path]}><NewMessage /></MemoryRouter>;
  const view = render(node());
  for (const update of [snapshot(20, null), snapshot(21, 21), snapshot(21, 21)]) {
    portfolio = update;
    view.rerender(node());
  }
  expect(!!screen.queryByRole("status")).toBe(expected);
  expect(postMessage).toHaveBeenCalledTimes(expected ? 1 : 0);
});

it("uses eligible arrivals, advances past muted events, and ignores initial and stale frames", () => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  const node = () => <MemoryRouter><NewMessage /></MemoryRouter>;
  const view = render(node());
  for (const s of [snapshot(12, null), snapshot(12, 12), snapshot(11, 11), snapshot(12, 12)]) {
    portfolio = s;
    view.rerender(node());
  }
  expect(screen.queryByRole("status")).toBeNull();
  expect(postMessage).not.toHaveBeenCalled();
  portfolio = snapshot(14, 13);
  view.rerender(node());
  expect(screen.getByRole("status")).toHaveTextContent("ETHUSDT");
  expect(postMessage.mock.calls).toEqual([["notify"]]);
  portfolio = { ...snapshot(18, 18), user: { id: "b" } };
  view.rerender(node());
  expect(screen.queryByRole("status")).toBeNull();
  expect(postMessage).toHaveBeenCalledOnce();
});

function retryBridge() {
  const postMessage = vi.fn((message: string) => {
    window.fdPaperDelivery!.onmessage!(new MessageEvent("message", { data: message.replace("notify:", "retry:") }));
  });
  vi.stubGlobal("fdPaperDevice", { postMessage: vi.fn() });
  vi.stubGlobal("fdPaperDelivery", { postMessage, onmessage: null });
  return postMessage;
}

it.each(["read", "muted", "logout", "switch", "still-unread"])("rechecks permission and ownership before retries (%s)", async state => {
  vi.useFakeTimers();
  const send = retryBridge();
  const node = () => <MemoryRouter><NewMessage /></MemoryRouter>;
  const view = render(node());
  portfolio = snapshot(11, 11);
  view.rerender(node());
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  expect(send).toHaveBeenCalledOnce();
  if (state === "read") portfolio = { ...portfolio, inbox: { ...portfolio.inbox, unread: 0 } };
  if (state === "muted") portfolio = snapshot(11, null);
  if (state === "logout") useAuth.getState().logout();
  if (state === "switch") portfolio = { ...snapshot(88, 88), user: { id: "b" } };
  view.rerender(node());
  await act(async () => { await vi.advanceTimersByTimeAsync(18000); });
  expect(send).toHaveBeenCalledTimes(state === "still-unread" ? 3 : 1);
  expect(localStorage.getItem("fd-practice:a:notified")).toBeNull();
});

it("holds an unread Android reminder in the background and sends once on foreground", () => {
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  const send = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage: send });
  const node = () => <MemoryRouter><NewMessage /></MemoryRouter>;
  const view = render(node());
  portfolio = snapshot(11, 11);
  view.rerender(node());
  expect(send).not.toHaveBeenCalled();
  hidden.mockReturnValue(false);
  view.rerender(node());
  expect(send.mock.calls).toEqual([["notify"]]);
  view.rerender(node());
  expect(send).toHaveBeenCalledOnce();
});
