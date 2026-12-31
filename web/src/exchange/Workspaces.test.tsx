import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { useLanguage } from "./language";
import { TerminalTools, useDesk } from "./Desk";
import { initial, workspaceStore } from "./workspaceStore";
import { useTicketDraft } from "./ticketDraft";
import OrderTicket from "./OrderTicket";
import TradingChart from "./TradingChart";
import type { OpenTrade } from "./types";

const run = vi.fn();
let signedIn = true;
vi.mock("./data", () => ({
  useExchange: () => ({
    run, signedIn,
    portfolio: { ...wallet, active: [{ ...btc, side: "LONG", id: "demo-position", product: "futures", status: "ACTIVE" } as unknown as OpenTrade] },
  }),
}));
// The Playwright suite uses the real canvas. Unit tests supply the point returned by Lightweight Charts.
vi.mock("./ChartPane", () => ({
  ChartGroup: class {},
  Pane: ({ controls }: { controls?: { pick?: (point: { price: number; time: number }) => void } }) =>
    controls?.pick && <button onClick={() => controls.pick!({ price: 51234.56, time: 20 })}>Pick</button>,
}));

const route = "/trade/BTCUSDT?side=buy&tf=1m#order";
function Workbench({ owner, paper = true, now = quotes.time }: { owner: string; paper?: boolean; now?: number }) {
  const { limit, setLimit, chartDraft, revision, pickChart, resetDraft } = useTicketDraft();
  const desk = useDesk(btc, vi.fn(), { owner, paper, markets: [btc], timeframe: "5m", product: "spot", onRestore: resetDraft });
  const { pathname, search, hash } = useLocation();
  return <>
    <output>{pathname + search + hash}</output>
    <TerminalTools desk={desk} options={false} />
    <TradingChart detail={quotes.detail!} draftRevision={revision} paper={paper} product="spot" choose={pickChart} market={btc} />
    {paper && <OrderTicket draftRevision={revision} chartDraft={chartDraft} product="spot"
      market={btc} snapshot={{ ...quotes, time: now }} limit={limit} setLimit={setLimit} />}
  </>;
}
const app = (owner = wallet.user.id, paper?: boolean, now?: number) => <MemoryRouter initialEntries={[route]}>
  <Workbench key={owner} owner={owner} paper={paper} now={now} />
</MemoryRouter>;
const getButton = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(getButton(name));
const qty = () => screen.getByRole("textbox", { name: "数量 BTC" });
const fill = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } });
const hotkey = (code: string, el: HTMLElement | Document = document, repeat = false) => {
  const event = { key: code, code: "Key" + code, shiftKey: true, repeat };
  fireEvent.keyDown(el, event);
  fireEvent.keyUp(el, event);
};

const showModal = HTMLDialogElement.prototype.showModal;
beforeEach(() => {
  localStorage.clear();
  signedIn = true;
  useLanguage.getState().set("zh");
  HTMLElement.prototype.scrollIntoView = vi.fn();
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  run.mockClear();
});
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.restoreAllMocks();
});

it("saves named layouts per owner and restores a clean ticket without reviving a side or hash", () => {
  const mounted = render(app());
  click("双图联动");
  fill(qty(), "0.000123");
  click("分时");
  click("图上触发价");
  expect(getButton("图上触发价")).toHaveAttribute("aria-pressed", "true");
  click("工作区");
  fill(screen.getByLabelText("工作区名称"), "  Test  ");
  click("保存工作区");
  const serialized = localStorage.getItem("fd-paper-terminal-v2:" + wallet.user.id)!;
  expect(serialized).not.toMatch(/0.000123|quantity|side|#order|account|limit|command/);
  expect(JSON.parse(serialized).state.saved).toMatchObject([
    { name: "Test", product: "spot", timeframe: "5m", symbol: "BTCUSDT", layout: { count: 2 } },
  ]);
  click("恢复工作区 Test");
  expect(qty()).toHaveValue("");
  expect(getButton("图上触发价")).toHaveAttribute("aria-pressed", "false");
  expect(getButton("分时")).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("/trade/BTCUSDT?tf=5m")).toBeVisible();
  click("单图");
  mounted.rerender(app("other", false));
  click("工作区");
  expect(screen.queryByText("Test")).toBeNull();
  mounted.unmount();
  render(app());
  click("工作区");
  click("恢复工作区 Test");
  expect(getButton("双图联动")).toHaveAttribute("aria-pressed", "true");
  click("工作区");
  click("删除工作区 Test");
  expect(workspaceStore(wallet.user.id).getState().saved).toEqual([]);
  expect(run).not.toHaveBeenCalled();
});

it("rejects malformed storage and only hydrates whitelisted display fields", () => {
  const key = "fd-paper-terminal-v2:" + wallet.user.id;
  const valid = { name: "BTC", symbol: "BTCUSDT", product: "spot", timeframe: "1d", layout: initial };
  localStorage.setItem(key, JSON.stringify({ state: {
    current: { ...initial, count: -1 },
    saved: [
      { ...valid, symbol: "BTCUSDT?side=sell" }, { ...valid, product: "__proto__" },
      { ...valid, timeframe: "unknown" }, { ...valid, layout: { ...initial, right: 12000 } },
      { ...valid, name: " " }, { ...valid, layout: { ...initial, trigger: 50000 }, command: "place" },
    ],
  } }));
  const stored = workspaceStore(wallet.user.id).getState();
  expect(stored.current).toEqual(initial);
  expect(stored.saved).toEqual([valid]);
  localStorage.setItem(key, "{");
  expect(workspaceStore(wallet.user.id).getState().saved).toEqual([]);
});

it("warns if the browser refuses a save", () => {
  render(app());
  click("工作区");
  fill(screen.getByLabelText("工作区名称"), "Core");
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw Error("quota"); });
  click("保存工作区");
  expect(screen.getByRole("alert")).toHaveTextContent("当前更改未保存");
});

it("keeps other tabs' named workspaces without auto-restoring their layout or losing a draft", () => {
  render(app());
  fill(qty(), "0.001");
  const other = workspaceStore(wallet.user.id);
  other.getState().patch({ count: 4 });
  other.getState().replace([{ name: "Remote", symbol: "BTCUSDT", product: "spot", timeframe: "5m", layout: initial }]);
  fireEvent(window, new StorageEvent("storage", { key: other.persist.getOptions().name }));
  expect(getButton("单图")).toHaveAttribute("aria-pressed", "true");
  expect(qty()).toHaveValue("0.001");
  click("双图联动");
  expect(workspaceStore(wallet.user.id).getState().saved[0].name).toBe("Remote");
  expect(run).not.toHaveBeenCalled();
});

it("uses price shortcuts and opens the existing confirmation even without swipe mode", () => {
  render(app());
  fill(qty(), "0.001");
  hotkey("P", qty());
  hotkey("P", document, true);
  expect(screen.queryByRole("dialog")).toBeNull();
  hotkey("B");
  const price = () => screen.getByRole("textbox", { name: "委托价格 USDT" });
  expect(price()).toHaveValue(btc.bid);
  hotkey("A");
  expect(price()).toHaveValue(btc.ask);
  hotkey("P");
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveTextContent(btc.ask);
  hotkey("B");
  expect(price()).toHaveValue(btc.ask);
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "确认练习下单" }));
  expect(run).toHaveBeenCalledOnce();
  expect(run).toHaveBeenCalledWith(expect.objectContaining({
    order: expect.objectContaining({ symbol: btc.symbol, quantity: "0.001", limit_price: btc.ask }),
  }));
});

it("invalidates a frozen preview on draft changes or an account switch", () => {
  const mounted = render(app());
  fill(qty(), "0.001");
  hotkey("P");
  expect(screen.getByRole("dialog")).toBeVisible();
  fill(qty(), "0.002");
  expect(screen.queryByRole("dialog")).toBeNull();
  hotkey("P");
  expect(screen.getByRole("dialog")).toHaveTextContent("0.002");
  mounted.rerender(app("other", false));
  hotkey("P");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(run).not.toHaveBeenCalled();
});

it("keeps layouts but not draft prices or reviews across sign-out and same-owner sign-in", () => {
  const mounted = render(app());
  click("工作区");
  fill(screen.getByLabelText("工作区名称"), "Desk");
  click("保存工作区");
  click("恢复工作区 Desk");
  fill(qty(), "0.001");
  hotkey("A");
  hotkey("P");
  expect(screen.getByRole("dialog")).toBeVisible();
  signedIn = false;
  mounted.rerender(app(""));
  hotkey("P");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: "工作区" })).toBeNull();
  expect(screen.queryByRole("button", { name: "图上触发价" })).toBeNull();
  signedIn = true;
  mounted.rerender(app());
  expect(qty()).toHaveValue("");
  expect(screen.queryByRole("textbox", { name: "委托价格 USDT" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  click("工作区");
  expect(getButton("恢复工作区 Desk")).toBeVisible();
  expect(run).not.toHaveBeenCalled();
});

it("ignores shortcuts on hidden mobile tickets and never revives a stale review", () => {
  const mounted = render(app());
  fill(qty(), "0.001");
  const ticket = document.getElementById("order")!;
  ticket.style.display = "none";
  hotkey("A");
  hotkey("P");
  ticket.style.display = "";
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("textbox", { name: "委托价格 USDT" })).toBeNull();
  hotkey("P");
  expect(getButton("确认练习下单")).toBeEnabled();
  mounted.rerender(app(wallet.user.id, true, quotes.time + 13));
  expect(getButton("确认练习下单")).toBeDisabled();
  mounted.rerender(app());
  expect(getButton("确认练习下单")).toBeDisabled();
  expect(run).not.toHaveBeenCalled();
});

it("discards the swipe review when the preference is turned off in another tab", () => {
  const key = "fd-practice:" + wallet.user.id + ":swipe";
  localStorage.setItem(key, "1");
  render(app());
  fill(qty(), "0.001");
  click("预览练习订单");
  expect(screen.getByRole("dialog")).toBeVisible();
  localStorage.removeItem(key);
  fireEvent(window, new StorageEvent("storage", { key }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(run).not.toHaveBeenCalled();
});

it.each([["图上下单", "委托价格"], ["图上触发价", "触发价格"]])("stages %s as a fresh reviewed order", (tool, price) => {
  render(app());
  fill(qty(), "0.005");
  click(tool);
  click("Pick");
  expect(qty()).toHaveValue("");
  expect(screen.getByRole("textbox", { name: price + " USDT" })).toHaveValue("51234.56");
  fill(qty(), "0.001");
  click("预览练习订单");
  expect(screen.getByRole("dialog")).toHaveTextContent("51234.56");
  expect(run).not.toHaveBeenCalled();
});

it("hides paper positions and price actions when an external account is selected", () => {
  const renderChart = (paper: boolean) => <MemoryRouter><TradingChart detail={quotes.detail!}
    product="futures" paper={paper} choose={vi.fn()} market={btc} /></MemoryRouter>;
  const mounted = render(renderChart(true));
  expect(getButton("止盈价")).toBeVisible();
  mounted.rerender(renderChart(false));
  for (const name of ["图上下单", "图上触发价", "止盈价", "止损价"]) {
    expect(screen.queryByRole("button", { name })).toBeNull();
  }
});
