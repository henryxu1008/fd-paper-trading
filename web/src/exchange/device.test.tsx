import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { notifyDevice, useDeviceSetting } from "./device";
import { translate } from "./language";

const original = Object.getOwnPropertyDescriptor(navigator, "serviceWorker");
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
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
    body: "New practice message. Open your inbox.", icon: "/fd-paper-192.png", tag: "fd-paper-inbox", silent: true,
  });
});

it("forwards only a fixed signal to the native permission gate", async () => {
  const postMessage = vi.fn();
  vi.stubGlobal("fdPaperDevice", { postMessage });
  await notifyDevice("private-account-id", translate.zh);
  expect(postMessage.mock.calls).toEqual([["notify"]]);
});

it("never assumes consent when the browser blocks preference storage", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw Error(); });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw Error(); });
  const setting = renderHook(() => useDeviceSetting("a", "swipe")).result;
  expect(setting.current[1](true)).toBe(false);
  expect(setting.current[0]).toBe(false);
});
