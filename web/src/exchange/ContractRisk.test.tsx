import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import Decimal from "decimal.js";
import { RiskMonitor } from "./ContractRisk";
import { EntryDetail } from "./EntryDetail";
import { estimate, liquidationLevel, riskTier } from "./estimate";
import ticketCases from "./contract-tiers.testdata.json";
import { btc, quotes, rules, wallet } from "./fixtures.testdata";
import { useLanguage } from "./language";
import OrderTicket from "./OrderTicket";
import { PositionDialog } from "./Protection";
import type { AccountRisk, OpenTrade, Portfolio, Product, Rules } from "./types";

const tiers = [
  { limit: "50000", max_leverage: 100, maintenance_rate: "0.005" },
  { limit: "250000", max_leverage: 50, maintenance_rate: "0.01" },
  { limit: "1000000", max_leverage: 20, maintenance_rate: "0.025" },
];
const contractRules: Rules = { ...rules, risk_tiers: tiers, funding_rate: "-0.0003", funding_interval: 28800 };
const snapshot = { ...quotes, rules: contractRules };
const risk: AccountRisk = {
  cross_ratio: null, cross_equity: wallet.available, cross_maintenance: "0",
  notional: "0", isolated_margin: "0", maintenance: "0", spendable: wallet.available,
  exposure: {}, warning: false, stale: false,
};
const active: OpenTrade = {
  id: "contract", symbol: btc.symbol, product: "futures", side: "LONG",
  quantity: "0.2", status: "ACTIVE", entry_price: btc.price, limit_price: null, mark: btc.price,
  leverage: 5, liquidation_price: null, strike: null, expires_at: null, created_at: quotes.time, collateral: "2000",
  fee: "4", unrealized_pnl: "0", margin_mode: "cross", position_mode: "one_way",
  plan: { stop_loss: "48000", take_profit: "56000", trail_pct: "3" },
};

let account: Portfolio;
const run = vi.fn();
vi.mock("./data", () => ({
  useExchange: () => ({ snapshot, signedIn: true, portfolio: account, run, stale: false, busy: false, unavailable: false }),
}));

function Ticket({ product }: { product: Product }) {
  const [limit, setLimit] = useState<string>();
  return <OrderTicket product={product} market={btc} snapshot={snapshot} limit={limit} setLimit={setLimit} />;
}
function app(product: Product = "futures") {
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><Ticket product={product} /></MemoryRouter>);
}
function change(label: string, value: string) {
  fireEvent.change(screen.getByRole(label.includes(" ") ? "textbox" : "combobox", { name: label }), { target: { value } });
}
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

const showModal = HTMLDialogElement.prototype.showModal;
beforeEach(() => {
  account = { ...wallet, risk };
  run.mockReset().mockResolvedValue("rejected");
  useLanguage.getState().set("zh");
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
});
afterEach(() => {
  cleanup();
  HTMLDialogElement.prototype.showModal = showModal;
});

describe("paper margin controls and estimates", () => {
  it.each(ticketCases)("mirrors admission and execution for $side at $basis USDT", row => {
    const positive = row.side === "LONG";
    const market = { ...btc, [positive ? "ask" : "bid"]: row.price };
    const calc = estimate({ product: "futures", positive, market, rules: contractRules, leverage: row.leverage,
      limit: row.limit, levels: [{ price: row.price, quantity: row.depth, total: row.depth }],
      duration: 300, offset: 0 }, row.size);
    const tier = riskTier(contractRules, calc.riskNotional);
    expect(calc.filled.toNumber()).toBe(row.depth);
    expect(calc.riskNotional.toFixed()).toBe(row.basis);
    expect(tier?.max_leverage).toBe(row.leverage);
    expect(tier?.maintenance_rate).toBe(row.rate);
    expect(liquidationLevel(calc.price, positive, row.leverage, tier!.maintenance_rate)).toBe(row.liquidation);
  });

  it("uses the full limit for the tier even when the entire order can fill cheaper", () => {
    app();
    click("限价单");
    change("委托价格 USDT", "51000");
    change("数量 BTC", "0.99");
    change("逐仓杠杆", "100");
    expect(screen.getByText("50,490 USDT")).toBeVisible();
    expect(screen.getByText("1%")).toBeVisible();
    expect(screen.queryByRole("button", { name: "练习开多 BTC" })).not.toBeInTheDocument();
    click("预览练习订单");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("50×");
    expect(run).not.toHaveBeenCalled();
  });

  it("includes tier boundaries, quote conversion and both sides", () => {
    expect(riskTier(contractRules, new Decimal("50000"))).toBe(tiers[0]);
    expect(riskTier(contractRules, new Decimal("50000.00000001"))).toBe(tiers[1]);
    expect(riskTier(contractRules, new Decimal("1000000"))).toBe(tiers[2]);
    expect(riskTier(contractRules, new Decimal("1000000.01"))).toBeUndefined();
    const price = new Decimal(100);
    expect(liquidationLevel(price, true, 5, "0.005")).toBe("80.40201005");
    expect(liquidationLevel(price, false, 5, "0.005")).toBe("119.40298507");
    expect(liquidationLevel(price, true, 1, "0.005")).toBeNull();
    const cross = { balance: new Decimal(1), quantity: new Decimal(3), fx: "150" };
    expect(liquidationLevel(price, true, 5, "0.005", cross)).toBe("50.25125628");
    expect(liquidationLevel(price, false, 5, "0.005", cross)).toBe("149.25373134");
  });

  it("sends the selected cross and one-way modes and displays negative funding", async () => {
    app();
    expect(screen.getByText("-0.03%")).toBeVisible();
    change("保证金模式", "cross");
    change("持仓模式", "one_way");
    change("全仓杠杆", "10");
    change("数量 BTC", "0.02");
    await act(async () => { click("练习开多 BTC"); });
    expect(run).toHaveBeenCalledWith({ action: "place", order: expect.objectContaining({
      margin_mode: "cross", position_mode: "one_way", side: "LONG", quantity: "0.02", leverage: 10,
    }) });
  });

  it("locks both modes, rejects opposite orders and checks existing leverage when crossing tiers", () => {
    account = { ...account, active: [{ ...active, leverage: 100 }], risk: { ...risk, exposure: { BTCUSDT: "45000" } } };
    app();
    expect(screen.getByLabelText("保证金模式")).toBeDisabled();
    expect(screen.getByLabelText("持仓模式")).toBeDisabled();
    expect(screen.getByText("随全仓风险变化")).toBeVisible();
    change("数量 BTC", "0.2");
    click("练习开多 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("50×");
    click("开空");
    change("数量 BTC", "0.002");
    click("练习开空 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("反向");
    expect(run).not.toHaveBeenCalled();
  });

  it("uses spendable rather than nominal balance and blocks spending stale collateral", () => {
    account = { ...account, risk: { ...risk, spendable: "20" } };
    app("spot");
    change("数量 BTC", "0.02");
    click("练习买入 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("可用练习金不足");
    cleanup();
    account = { ...account, risk: { ...risk, stale: true, spendable: "0" } };
    app();
    expect(screen.getByRole("alert")).toHaveTextContent("全仓报价已过期");
    expect(run).not.toHaveBeenCalled();
  });

  it("edits a cross scenario independently without changing live inputs or placing orders", () => {
    app();
    change("数量 BTC", "0.2");
    click("强平计算器");
    const calc = within(screen.getByRole("dialog"));
    const edit = (name: string, value: string) => fireEvent.change(calc.getByRole(name.includes(" ") ? "textbox" : "combobox", { name }), { target: { value } });
    edit("保证金模式", "cross");
    edit("开仓价 USDT", "50000");
    edit("开仓前可用余额 USDT", "100");
    expect(calc.getByRole("alert")).toHaveTextContent("余额需覆盖");
    edit("开仓前可用余额 USDT", "3000");
    expect(calc.getByRole("status")).toHaveTextContent("35,195.9798995 USDT");
    edit("数量 BTC", "0.02");
    expect(calc.getByRole("status")).toHaveTextContent("无正强平价");
    expect(document.querySelector("#order select")).toHaveValue("isolated");
    expect(document.querySelector('#order input[placeholder="0.00"]')).toHaveValue("0.2");
    expect(run).not.toHaveBeenCalled();
  });

  it("updates live risk and switches to a stale warning when feed freshness is lost", () => {
    const current = { ...risk, cross_ratio: "82.14", warning: true };
    const view = render(<RiskMonitor risk={current} stale={false} />);
    expect(screen.getByText("82.14%")).toBeVisible();
    expect(screen.getByText("强平风险预警")).toBeVisible();
    view.rerender(<RiskMonitor risk={current} stale />);
    expect(screen.getByText("估值待更新")).toBeVisible();
  });

  it("distinguishes a portfolio cash shortfall from a liquidation warning", () => {
    const current = { ...risk, cross_ratio: "30", spendable: "0", portfolio_margin: "547.5",
      stress_pct: "5", stress_reserve: "497.5", stress_deficit: "3" };
    render(<RiskMonitor risk={current} stale={false} />);
    expect(screen.getByText("组合保证金不足")).toBeVisible();
    expect(screen.getByText("547.5")).toBeVisible();
    expect(screen.getByText(/全仓压力缓冲/)).toHaveTextContent("±5%");
    expect(screen.queryByText("强平风险预警")).toBeNull();
  });

  it("uses the recorded maintenance, mode and paid rate in the ledger", () => {
    render(<EntryDetail onClose={vi.fn()} entry={{
      sequence: 5, time: snapshot.time, kind: "FUNDING", amount: "0", balance: "9500", symbol: btc.symbol,
      product: "futures", side: "LONG", funding_rate: "0.0005", funding: "-0.05",
      plan: { margin_mode: "cross", position_mode: "one_way", maintenance_rate: "0.025" },
    }} />);
    for (const value of ["全仓", "单向", "2.5%", "0.05%", "-0.05 USDT"]) expect(screen.getByText(value)).toBeVisible();
  });

  it("preserves the other exit and trailing percent when confirming a dragged TP line", async () => {
    account = { ...account, active: [active] };
    render(<PositionDialog id={active.id} initial="protect" close={vi.fn()} suggested={{ take_profit: "55000" }} />);
    expect(screen.queryByRole("button", { name: "追加保证金" })).toBeNull();
    click("保存设置");
    expect(await screen.findByText(/请求未完成/)).toBeVisible();
    expect(run).toHaveBeenCalledWith(expect.objectContaining({
      id: active.id, action: "protect", stop_loss: "48000", take_profit: "55000", trail_pct: "3",
    }));
  });
});

describe("spot OCO", () => {
  it("retains the cancelled limit and identifies a stop-market fill on the ledger", () => {
    render(<EntryDetail onClose={vi.fn()} entry={{
      sequence: 5, time: snapshot.time, kind: "SELL", amount: "1", balance: "9500", symbol: btc.symbol,
      product: "spot", side: "SELL", limit_price: null,
      plan: { oco: true, oco_limit: "52000", oco_leg: "stop", stop_price: "45000" },
    }} />);
    for (const value of ["52,000 USDT", "45,000 USDT", "触发市价单"]) expect(screen.getByText(value)).toBeVisible();
  });

  it("prices buy reservation at the stop, requires a resting limit and sends only one order", async () => {
    app("spot");
    click("OCO");
    change("数量 BTC", "0.01");
    change("触发价格 USDT", "52000");
    change("委托价格 USDT", "51000");
    click("练习OCO 买入 BTC");
    expect(screen.getByRole("alert")).toHaveTextContent("OCO 买入限价");
    expect(run).not.toHaveBeenCalled();
    change("委托价格 USDT", "45000");
    expect(screen.getByText("520.52 USDT")).toBeVisible();
    await act(async () => { click("练习OCO 买入 BTC"); });
    expect(run).toHaveBeenCalledTimes(1);
    expect(run).toHaveBeenCalledWith({ action: "place", order: expect.objectContaining({
      oco: true, side: "BUY", quantity: "0.01", limit_price: "45000", stop_price: "52000",
    }) });
  });

  it("locks no more than the owned quantity for a sell and clears both legs on market switch", async () => {
    run.mockResolvedValue("confirmed");
    app("spot");
    click("卖出");
    click("OCO");
    change("触发价格 USDT", "45000");
    change("委托价格 USDT", "52000");
    click("100%");
    await act(async () => { click("练习OCO 卖出 BTC"); });
    expect(run.mock.calls[0][0].order).toMatchObject({ side: "SELL", quantity: "0.01", oco: true });
    expect(run.mock.calls[0][0].order).not.toHaveProperty("time_in_force");
    click("市价单");
    click("100%");
    await act(async () => { click("练习卖出 BTC"); });
    expect(run.mock.calls[1][0].order).toEqual({
      side: "SELL", symbol: btc.symbol, product: "spot", quantity: "0.01", quoted_at: snapshot.time, time_in_force: "IOC",
    });
  });
});
