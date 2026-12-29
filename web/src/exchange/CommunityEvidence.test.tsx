import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Community, rankTraders, type Listing } from "./Community";
import { AttributionDialog, ReturnEvidence } from "./CommunityEvidence";
import { quotes, wallet } from "./fixtures.testdata";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ portfolio: wallet, snapshot: quotes }) }));

const oldShow = HTMLDialogElement.prototype.showModal;
const listing: Listing = {
  id: "current", alias: "River", symbol: "BTCUSDT", template: "dca", params: { interval_bars: 1 },
  started_at: 10, followers: 1, holding: false, mine: false,
  performance: { fills: 8, exits: 4, wins: 3, realized_pct: 3 },
  assessment: { grade: "A", drawdown_pct: 4.25, sell_days: 3 },
};
const detail = {
  listing: listing.id, days: 30, as_of: wallet.time, performance: listing.performance, assessment: listing.assessment,
  daily: [{ day: 86400, fills: 2, exits: 1, contribution_pp: 3, orders: [28, 27] }],
};
const plan = { id: "copy-uuid", alias: "East", symbol: "BTCUSDT" };
const page = {
  plan_id: plan.id, as_of: 50, before: 20,
  groups: [{ reason: "SIGNAL", fills: 21, exits: 10, fees: "0.4567", realized: "-8.77" }],
  comparison: { matched: 16, mean_gap_bps: "-1.7", mean_lag_seconds: "8" },
  items: [{ sequence: 20, time: wallet.time, side: "SELL", reason: "SIGNAL", price: "201",
    quantity: "0.56", fee: "0.1", realized: "-1", signal_seconds: 30, slippage_bps: "0.2" }],
};
let client: QueryClient;
function Wrapper({ children }: { children: React.ReactNode }) {
  return <QueryClientProvider client={client}>
    <MemoryRouter future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>{children}</MemoryRouter>
  </QueryClientProvider>;
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});
afterEach(() => {
  expect(api.post).not.toHaveBeenCalled();
  cleanup();
  client.clear();
  vi.resetAllMocks();
  HTMLDialogElement.prototype.showModal = oldShow;
});

it("sorts by grade and increasing drawdown, placing missing and unverifiable metrics last", () => {
  const risk: Listing = { ...listing, assessment: { grade: "B", sell_days: 4, drawdown_pct: 1 } };
  const unknown: Listing = { ...listing, assessment: null,
    performance: { fills: 8, exits: 4, wins: 4, realized_pct: null } };
  expect(rankTraders([unknown, risk, listing], "grade")).toEqual([listing, risk, unknown]);
  expect(rankTraders([unknown, listing, risk], "drawdown")).toEqual([risk, listing, unknown]);
  expect(rankTraders([unknown, listing], "win")).toEqual([listing, unknown]);
});

it("opens only shared evidence in the chosen window and keeps order links private", async () => {
  api.get.mockImplementation(async (path: string, options: { params: { days: string } }) => {
    if (path === "/exchange/traders") return { data: { items: [listing, {
      ...listing, id: "private", alias: "Plain", selling: true, performance: null, assessment: null,
    }] } };
    return { data: { ...detail, days: Number(options.params.days) } };
  });
  render(<Community owner="guest" plans={[]} />, { wrapper: Wrapper });
  await screen.findByText("未公开绩效");
  expect(screen.getByText("卖出中")).toBeVisible();
  fireEvent.change(screen.getByLabelText("统计窗口"), { target: { value: "7" } });
  fireEvent.click(await screen.findByRole("button", { name: "收益核验" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByText("+3.0000");
  expect(dialog.getByText("4.25%")).toBeVisible();
  expect(dialog.queryByRole("link")).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/exchange/traders/current/evidence",
    expect.objectContaining({ params: { days: "7" } }));
});

it("links the publisher’s own ledger and drops prior evidence if scope changes or sharing ends", async () => {
  api.get.mockResolvedValueOnce({ data: detail }).mockRejectedValueOnce(new Error("withdrawn"));
  const view = render(<ReturnEvidence owner="me" row={{ ...listing, mine: true }} days="30" close={vi.fn()} />, { wrapper: Wrapper });
  expect(await screen.findByRole("link", { name: /#28/ })).toHaveAttribute("href", "/orders?order_id=copy-28");
  view.rerender(<ReturnEvidence owner="other" row={listing} days="30" close={vi.fn()} />);
  await screen.findByRole("alert");
  expect(screen.queryByText("+3.0000")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

it("attributes archived fills, maintains the ledger watermark and rejects mismatched pages", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [{ ...plan, started_at: 100 }], before: null } })
    .mockResolvedValueOnce({ data: page })
    .mockResolvedValueOnce({ data: { ...page, as_of: 78 } });
  render(<AttributionDialog owner="me" close={vi.fn()} />, { wrapper: Wrapper });
  fireEvent.click(await screen.findByRole("button", { name: /East/ }));
  expect(await screen.findByText("-1.7000 bp")).toBeVisible();
  expect(screen.getByText("8 s")).toBeVisible();
  expect(screen.getByText("-8.77")).toBeVisible();
  expect(screen.getByText("30 s")).toBeVisible();
  expect(screen.getByRole("link")).toHaveAttribute("href", "/orders?order_id=copy-20");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByRole("alert");
  expect(api.get).toHaveBeenLastCalledWith("/exchange/copies/copy-uuid/attribution",
    expect.objectContaining({ params: { before: 20, as_of: 50 } }));
  expect(screen.queryByText("-8.77")).toBeNull();
});
