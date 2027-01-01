import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { TimedOptionSettings, TimedOptions } from "./TimedOptions";

const { run } = vi.hoisted(() => ({ run: vi.fn() }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, run }) }));
vi.mock("../api/client", () => ({ api: { get: vi.fn(), put: vi.fn() } }));

const rates = { 120: null, 300: 1500, 600: 2500, 1200: 3000, 1800: null };
const showModal = HTMLDialogElement.prototype.showModal;
beforeEach(() => { HTMLDialogElement.prototype.showModal = function () { this.open = true; }; });
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
  vi.resetAllMocks();
});

function open(view: ReactNode) {
  const query = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  vi.mocked(api.get).mockResolvedValue({ data: { revision: 4, rates } });
  render(<MemoryRouter><QueryClientProvider client={query}>{view}</QueryClientProvider></MemoryRouter>);
}

it("requires an enabled expiry and submits the reviewed USDT amount and direction", async () => {
  run.mockResolvedValue("confirmed");
  open(<TimedOptions market={btc} snapshot={quotes} wallet={wallet} />);
  const expiry = await screen.findByRole("group",{name:"结算期"});
  expect(within(expiry).getAllByRole("button")).toHaveLength(5);
  expect(within(expiry).getByRole("button",{name:/120 秒/})).toBeDisabled();
  expect(screen.getByRole("button", { name: "看涨" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "25%" })).toBeDisabled();
  fireEvent.click(within(expiry).getByRole("button",{name:/10 分钟.*25%/}));
  fireEvent.click(screen.getByRole("button", { name: "25%" }));
  expect(screen.getByLabelText("下单金额（USDT）")).toHaveValue("2300.00");
  expect(screen.getByText("+575 USDT")).toBeVisible();
  fireEvent.change(screen.getByLabelText("下单金额（USDT）"), { target: { value: "20.00" } });
  expect(screen.getByText("+5 USDT")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "看跌" }));
  const review = screen.getByRole("dialog", { name: "核对期权订单" });
  expect(review).toHaveTextContent("看跌 · 10 分钟");
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(within(review).getByRole("button", { name: "确认下单" }));
  expect(run).toHaveBeenCalledTimes(1);
  expect(run).toHaveBeenCalledWith({ action: "place", order: {
    symbol: btc.symbol, quoted_at: quotes.time, product: "options", side: "PUT", duration: 600,
    stake_usdt: "20.00", return_bps: 2500,
  } });
});

it("saves percentages as basis points and leaves unconfigured periods disabled", async () => {
  vi.mocked(api.put).mockResolvedValue({ data: { revision: 5, rates: { ...rates, 120: 1025 } } });
  open(<TimedOptionSettings />);
  fireEvent.change(await screen.findByLabelText(/120 秒/), { target: { value: "10.25" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(await screen.findByText("期权盈利比例已保存。")).toBeVisible();
  expect(api.put).toHaveBeenCalledWith("/exchange/admin/options/terms", { revision: 4, rates: { ...rates, 120: 1025 } });
});


it("shows a pending expiry without inventing a payout and uses the booked result", async () => {
  const trade = { id:"open", product:"options", side:"CALL", symbol:btc.symbol, status:"ACTIVE", quantity:"1",
    entry_price:"50000", limit_price:null, mark:"50001", leverage:null, liquidation_price:null, strike:"50000",
    expires_at:quotes.time, created_at:quotes.time-120, collateral:"10", fee:"0", unrealized_pnl:null,
    plan:{timed_return_bps:1500} } as const;
  const running = {...trade,expires_at:quotes.time+75,created_at:quotes.time-45};
  open(<TimedOptions market={btc} snapshot={quotes} wallet={{...wallet,active:[running]}}/>);
  expect(await screen.findByRole("timer")).toHaveTextContent("01:15");
  expect(screen.getByText("+1.5 USDT")).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute("max","120");
  cleanup();
  open(<TimedOptions market={btc} snapshot={quotes} wallet={{...wallet,active:[trade]}}/>);
  expect(await screen.findByRole("timer")).toHaveTextContent("等待结算");
  expect(screen.queryByText("+1.5 USDT")).toBeNull();
  cleanup();
  const entry = {...trade,kind:"EXPIRED",price:"50001",amount:"11.5",sequence:3,time:quotes.time,
    balance:"10001.5",realized_pnl:"1.5"} as const;
  open(<TimedOptions market={btc} snapshot={quotes} wallet={{...wallet,history:{entries:[entry],before:null}}}/>);
  expect(await screen.findByText("+1.5 USDT")).toBeVisible();
  expect(screen.getByText("11.5 USDT")).toBeVisible();
  expect(screen.queryByRole("timer")).toBeNull();
});
