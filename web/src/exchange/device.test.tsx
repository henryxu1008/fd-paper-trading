import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { notifyDevice, observeNotificationSession, useDeviceSetting, useNotificationPermission } from "./device";
import { useAuth } from "../store/auth";
import { translate } from "./language";

const locks = Object.getOwnPropertyDescriptor(navigator, "locks");
const original = Object.getOwnPropertyDescriptor(navigator, "serviceWorker");
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  if (locks) Object.defineProperty(navigator, "locks", locks);
  if (original) Object.defineProperty(navigator, "serviceWorker", original);
  else Reflect.deleteProperty(navigator, "serviceWorker");
  localStorage.clear();
});

it("requires permission and the current owner's consent, including after a delayed service worker lookup", async () => {
  const show = vi.fn();
  const permission = { permission: "granted" };
  vi.stubGlobal("Notification", permission);
  Object.defineProperty(navigator, "serviceWorker", { configurable: true,
    value: { getRegistration: async () => ({ active: true, showNotification: show }) } });
  const setting = renderHook(() => useDeviceSetting("a", "notifications")).result;
  expect(setting.current[0]).toBe(false);
  await notifyDevice("a", translate.en);
  act(() => { setting.current[1](true); });
  await notifyDevice("b", translate.en);
  const pending = notifyDevice("a", translate.en);
  act(() => { setting.current[1](false); });
  await pending;
  expect(show).not.toHaveBeenCalled();
  act(() => { setting.current[1](true); });
  permission.permission = "denied";
  await notifyDevice("a", translate.en);
  expect(show).not.toHaveBeenCalled();
  permission.permission = "granted";
  await notifyDevice("a", translate.en);
  expect(show).toHaveBeenCalledWith("FD Paper", {
    body: "New account notification. Open your inbox.", icon: "/fd-paper-192.png", tag: "fd-paper-inbox", silent: true,
  });
});

it("forwards only a fixed signal to the native permission gate", async () => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  await notifyDevice("private-account-id", translate.zh);
  expect(postMessage.mock.calls).toEqual([["notify"]]);
});

it("does not replay an older arrival across tabs or leak its account to the native bridge", async () => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  const send = (owner: string, id: number, active = true) =>
    notifyDevice(owner, translate.zh, { id, valid: () => active });
  await send("a", 24);
  await send("a", 24);
  await send("a", 23);
  await send("b", 23);
  await send("b", 25, false);
  expect(postMessage.mock.calls).toEqual([["notify"], ["notify"]]);
});

it("deduplicates per installation and suppresses delivery after another device read the message", async () => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  const first = new Map<string, string>(), second = new Map<string, string>();
  let device = first;
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => device.get(key) ?? null,
    setItem: (key: string, value: string) => device.set(key, value),
  });
  const send = (valid = true) => notifyDevice("owner", translate.zh, { id: 28, valid: () => valid });
  expect(await send()).toBe("legacy");
  expect(await send()).toBe("muted");
  device = second;
  expect(await send(false)).toBe("muted");
  expect(second.size).toBe(0);
  expect(await send()).toBe("legacy");
  expect(await send()).toBe("muted");
  expect(postMessage).toHaveBeenCalledTimes(2);
});

it("rechecks a pending arrival after a delayed permission lookup", async () => {
  const show = vi.fn();
  vi.stubGlobal("Notification", { permission: "granted" });
  Object.defineProperty(navigator, "serviceWorker", { configurable: true,
    value: { getRegistration: async () => ({ active: true, showNotification: show }) } });
  const setting = renderHook(() => useDeviceSetting("a", "notifications")).result;
  act(() => { setting.current[1](true); });
  let active = true;
  const pending = notifyDevice("a", translate.zh, { id: 1, valid: () => active });
  active = false;
  await pending;
  expect(show).not.toHaveBeenCalled();
});

it("never assumes consent when the browser blocks preference storage", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw Error(); });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw Error(); });
  const setting = renderHook(() => useDeviceSetting("a", "swipe")).result;
  expect(setting.current[1](true)).toBe(false);
  expect(setting.current[0]).toBe(false);
});

it("serializes overlapping background arrivals without Web Locks and releases the queue after failure", async () => {
  const show = vi.fn().mockRejectedValueOnce(new Error("try again")).mockResolvedValue(undefined);
  vi.stubGlobal("Notification", { permission: "granted" });
  Object.defineProperty(navigator, "serviceWorker", { configurable: true,
    value: { getRegistration: async () => ({ active: true, showNotification: show }) } });
  Object.defineProperty(navigator, "locks", { configurable: true, value: undefined });
  localStorage.setItem("fd-practice:a:notifications", "1");
  const attempt = () => notifyDevice("a", translate.en, { id: 20, valid: () => true });
  expect(await Promise.all([attempt(), attempt(), attempt()])).toEqual(["retry", "posted", "muted"]);
  expect(show).toHaveBeenCalledTimes(2);
  expect(localStorage.getItem("fd-practice:a:notified")).toBe("20");
});

it("tracks system permission changes on return and dismisses only app alerts on session changes", async () => {
  const permission = { permission: "granted" };
  vi.stubGlobal("Notification", permission);
  const close = vi.fn();
  const getNotifications = vi.fn().mockResolvedValue([{ close }]);
  Object.defineProperty(navigator, "serviceWorker", { configurable: true,
    value: { getRegistration: async () => ({ getNotifications }) } });
  const settings = renderHook(useNotificationPermission);
  expect(settings.result.current).toBe("granted");
  permission.permission = "denied";
  act(() => { window.dispatchEvent(new Event("focus")); });
  expect(settings.result.current).toBe("denied");
  useAuth.getState().setToken("previous");
  const detach = observeNotificationSession();
  try {
    await act(async () => useAuth.getState().setToken("next"));
    await act(async () => useAuth.getState().logout());
    expect(close).toHaveBeenCalledTimes(2);
    expect(getNotifications).toHaveBeenCalledWith({ tag: "fd-paper-inbox" });
  } finally { detach(); useAuth.getState().logout(); }
});

it("closes a late alert if the account changed while the system was posting", async () => {
  const close = vi.fn();
  let active = true;
  const registration = {
    active: true, showNotification: async () => { active = false; }, getNotifications: async () => [{ close }],
  };
  vi.stubGlobal("Notification", { permission: "granted" });
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { getRegistration: async () => registration } });
  localStorage.setItem("fd-practice:a:notifications", "1");
  expect(await notifyDevice("a", translate.en, { id: 22, valid: () => active })).toBe("muted");
  expect(close).toHaveBeenCalledOnce();
  expect(localStorage.getItem("fd-practice:a:notified")).toBeNull();
});

it("advances the cross-tab watermark only after a successful service worker post", async () => {
  const show = vi.fn().mockRejectedValueOnce(new Error("worker restarting")).mockResolvedValue(undefined);
  vi.stubGlobal("Notification", { permission: "granted" });
  Object.defineProperty(navigator, "serviceWorker", { configurable: true,
    value: { getRegistration: async () => ({ active: true, showNotification: show }) } });
  localStorage.setItem("fd-practice:a:notifications", "1");
  const attempt = () => notifyDevice("a", translate.en, { id: 19, valid: () => true });
  expect(await attempt()).toBe("retry");
  expect(localStorage.getItem("fd-practice:a:notified")).toBeNull();
  expect(await attempt()).toBe("posted");
  expect(localStorage.getItem("fd-practice:a:notified")).toBe("19");
  await attempt();
  expect(show).toHaveBeenCalledTimes(2);
});

it("accepts only a matching Android receipt, releases the lock on timeout, and never sends account data", async () => {
  vi.useFakeTimers();
  try {
    const legacy = vi.fn();
    vi.stubGlobal("fdPaperDevice", { postMessage: legacy });
    const bridge = { postMessage: vi.fn(), onmessage: null as ((event: MessageEvent) => void) | null };
    vi.stubGlobal("fdPaperDelivery", bridge);
    const cursor = "fd-practice:private-owner:notified";
    const attempt = () => notifyDevice("private-owner", translate.en, { id: 43, valid: () => true });
    const first = attempt();
    const delayed = bridge.onmessage!;
    const [, firstId] = bridge.postMessage.mock.calls[0][0].split(":");
    bridge.onmessage!(new MessageEvent("message", { data: "posted:wrong" }));
    await vi.advanceTimersByTimeAsync(1500);
    expect(await first).toBe("retry");
    expect(bridge.onmessage).toBeNull();
    const second = attempt();
    const [, secondId] = bridge.postMessage.mock.calls[1][0].split(":");
    delayed(new MessageEvent("message", { data: "posted:" + firstId }));
    bridge.onmessage!(new MessageEvent("message", { data: "posted:" + firstId }));
    bridge.onmessage!(new MessageEvent("message", { data: "muted:" + secondId }));
    expect(await second).toBe("muted");
    expect(localStorage.getItem(cursor)).toBeNull();
    const third = attempt();
    const [, thirdId] = bridge.postMessage.mock.calls[2][0].split(":");
    bridge.onmessage!(new MessageEvent("message", { data: "posted:" + thirdId }));
    expect(await third).toBe("posted");
    expect(localStorage.getItem(cursor)).toBe("43");
    await attempt();
    expect(bridge.postMessage.mock.calls).toEqual(Array(3).fill([expect.stringMatching(/^notify:[a-f0-9]{32}$/)]));
    expect(new Set([firstId, secondId, thirdId]).size).toBe(3);
    expect(legacy).not.toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});
