import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { btc, wallet } from "./fixtures.testdata";
import { FirstTrade } from "./FirstTrade";
import type { Entry, Portfolio } from "./types";

const data = vi.hoisted(() => ({ signedIn: true, portfolio: undefined as Portfolio | undefined,
  stale: false, walletFailed: false, checking: false, busy: false }));
vi.mock("./data", () => ({ useExchange: () => data }));

function entry(sequence: number, kind: Entry["kind"], patch: Partial<Entry> = {}): Entry {
  return { sequence, kind, time: btc.observed_at, amount: "0", balance: "10000", ...patch };
}
const grant = entry(1, "GRANT");
const spot = { symbol: btc.symbol, id: "receipt", product: "spot" as const };
const fill = entry(2, "BUY", spot);
function load(...entries: Entry[]) {
  data.portfolio = { ...wallet, holdings: [], sequence: entries[0]?.sequence, history: { entries, before: null } };
  return data.portfolio;
}
const guide = (symbol = btc.symbol) => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <FirstTrade market={{ ...btc, symbol }} />
</MemoryRouter>;

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  Object.assign(data, { signedIn: true, portfolio: undefined, stale: false, walletFailed: false, checking: false, busy: false });
});

describe("guide from a committed practice ledger", () => {
  it("distinguishes a pending reservation from a partial fill and links the latter to its parent and UTC day", () => {
    const hold = entry(2, "HOLD", spot);
    const balance = load(hold, grant);
    balance.active = [{ ...spot, status: "PENDING" } as Portfolio["active"][number]];
    const page = render(guide());
    expect(screen.getByRole("link", { name: "核对这笔委托" })).toHaveAttribute("href", expect.stringContaining("order_id=receipt"));
    expect(screen.queryByRole("link", { name: "查看复盘" })).toBeNull();
    const first = entry(3, "BUY", { ...spot, id: "child", parent_id: "receipt", time: 1735689600 });
    load(first, hold, grant);
    page.rerender(guide());
    expect(screen.getByRole("link", { name: "查看成交单" })).toHaveAttribute("href",
      "/orders?symbol=BTCUSDT&product=spot&source=manual&order_id=receipt");
    expect(screen.getByRole("link", { name: "查看复盘" })).toHaveAttribute("href",
      "/review?symbol=BTCUSDT&product=spot&source=manual&start=2025-01-01&end=2025-01-01");
    const second = entry(4, "BUY", { ...spot, id: "child-2", parent_id: "receipt" });
    load(second, first, hold, grant);
    page.rerender(guide());
    expect(screen.getByRole("link", { name: "查看成交单" })).toHaveAttribute("href", expect.stringContaining("order_id=receipt"));
    load(entry(5, "SELL", { ...spot, id: "second" }), second, first, hold, grant);
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
  });

  it("ignores a cancelled hold and isolates dismissals by owner and practice reset", () => {
    load(entry(3, "CANCEL", spot), entry(2, "HOLD", spot), grant);
    const page = render(guide());
    expect(screen.getByText(/输入数量/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "收起练习提示" }));
    expect(screen.queryByRole("region")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "继续练习引导" }));
    expect(screen.getByRole("region", { name: "第一笔练习订单" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "收起练习提示" }));
    const other = load(grant);
    other.user = { ...wallet.user, id: "other" };
    page.rerender(guide());
    expect(screen.getByText(/输入数量/)).toBeVisible();
    load(fill, grant);
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    load(entry(3, "RESET"), fill, grant).reset_at = fill.time;
    page.rerender(guide());
    expect(screen.getByText(/输入数量/)).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("suppresses mismatched, stale, truncated or non-manual history and waits for confirmed results", () => {
    load(fill, grant);
    const page = render(guide("ETHUSDT"));
    expect(screen.queryByRole("region")).toBeNull();
    for (const key of ["walletFailed", "checking", "busy"] as const) {
      data[key] = true;
      page.rerender(guide());
      expect(screen.queryByRole("region")).toBeNull();
      data[key] = false;
    }
    load(fill, grant).sequence = 3;
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    load(entry(3, "BUY", spot), grant);
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    load(fill).history.before = 2;
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    load(entry(2, "COPY_BUY", spot), grant);
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    load(grant);
    data.stale = true;
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
    data.stale = false;
    data.signedIn = false;
    load(fill, grant);
    page.rerender(guide());
    expect(screen.queryByRole("region")).toBeNull();
  });
});
