import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { acceptsTicket, afterLogin } from "./routes";
import { checkSettings, latestSettings, validBudgets } from "./quickSettings";
import { useLanguage } from "./language";
import OrderTicket from "./OrderTicket";

const run = vi.hoisted(() => vi.fn());
vi.mock("./data", () => ({ useExchange: () => ({ portfolio: wallet, signedIn: true, run }) }));

const profile = { owner: wallet.user.id, revision: 1, symbols: ["ETHUSDT"], amounts: ["10", "25.5"] };
describe("quick settings", () => {
  it("isolates owner and revision even when an older read arrives after a save", () => {
    expect(checkSettings(wallet.user.id, profile)).toEqual(profile);
    expect(() => checkSettings("someone-else", profile)).toThrow();
    expect(latestSettings(profile, { ...profile, revision: 0, symbols: [] })).toBe(profile);
    expect(latestSettings(profile, { ...profile, revision: 2 })).toMatchObject({ revision: 2 });
    expect(() => checkSettings(wallet.user.id, { ...profile, symbols: [] })).toThrow();
    expect(() => checkSettings(wallet.user.id, { ...profile, symbols: ["ETHUSDT", "ETHUSDT"] })).toThrow();
    expect(() => checkSettings(wallet.user.id, { ...profile, symbols: ["BTCUSDT?side=sell"] })).toThrow();
  });

  it("matches decimal, uniqueness and size limits", () => {
    expect(validBudgets(["2", "2.01", "999999999.99"])).toBe(true);
    for (const amounts of [[], ["1.99"], ["1e2"], ["3.001"], ["3.000"], ["3", "3.0"], ["1000000000"],
      ["5", "6", "7", "8", "9"]]) expect(validBudgets(amounts)).toBe(false);
  });

  it("binds the compact path to its exact spot pair", () => {
    expect(afterLogin("/quick/ETHUSDT")).toBe("/quick/ETHUSDT");
    expect(afterLogin("/quick/../../wallet")).toBe("/trade/BTCUSDT");
    expect(acceptsTicket("/quick/btcusdt", "spot", "BTCUSDT")).toBe(true);
    expect(acceptsTicket("/quick/btcusdt", "futures", "BTCUSDT")).toBe(false);
    expect(acceptsTicket("/quick/ethusdt", "spot", "BTCUSDT")).toBe(false);
    expect(acceptsTicket("/trade/btcusdt", "options", "BTCUSDT")).toBe(false);
    expect(acceptsTicket("/options/btcusdt", "options", "BTCUSDT")).toBe(true);
  });
});

const show = HTMLDialogElement.prototype.showModal;
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useLanguage.getState().set("zh");
  localStorage.clear();
  run.mockReset().mockResolvedValue("accepted");
});
afterEach(() => {
  HTMLDialogElement.prototype.showModal = show;
  cleanup();
});

function ticket(ask: string, blocked = false) {
  const market = { ...btc, ask };
  const snapshot = { ...quotes, markets: [market], detail: { ...quotes.detail!,
    book: { ...quotes.detail!.book, asks: [{ price: ask, quantity: 1, total: 1 }] } } };
  return <MemoryRouter initialEntries={["/quick/BTCUSDT"]} future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>
    <OrderTicket product="spot" market={market} snapshot={snapshot} quickAmounts={["100"]}
      blocked={blocked ? "discipline_orders" : undefined} />
  </MemoryRouter>;
}

it("keeps the exact fee-aware quantity across ticks and submits only the reviewed spot market terms", async () => {
  const view = render(ticket("50000"));
  expect(screen.queryByText("限价单")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "100" }));
  fireEvent.click(screen.getByRole("button", { name: "预览模拟订单" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("0.001998");
  view.rerender(ticket("50500"));
  expect(run).not.toHaveBeenCalled();
  expect(screen.getByRole("dialog")).toHaveTextContent("0.001998");
  fireEvent.click(screen.getByRole("button", { name: "确认模拟下单" }));
  await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
  expect(run).toHaveBeenCalledWith({ action: "place", order: {
    symbol: "BTCUSDT", side: "BUY", product: "spot", time_in_force: "IOC", quoted_at: quotes.time, quantity: "0.001998",
  } });
});

it("withdraws an open preview when new risk blocks arrive", () => {
  const view = render(ticket("50000"));
  fireEvent.click(screen.getByRole("button", { name: "100" }));
  fireEvent.click(screen.getByRole("button", { name: "预览模拟订单" }));
  expect(screen.getByRole("dialog")).toBeVisible();
  view.rerender(ticket("50000", true));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("button", { name: "预览模拟订单" })).toBeDisabled();
  expect(run).not.toHaveBeenCalled();
});
