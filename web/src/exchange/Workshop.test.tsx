import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { btc, quotes, wallet } from "./fixtures.testdata";
import { useLanguage } from "./language";
import Strategies from "./Strategies";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./EquityCurve", () => ({ EquityCurve: ({ values }: { values: number[] }) => <div role="img">{values.join("/")}</div> }));

const spec = {
  symbol: btc.symbol, template: "sma_cross", params: { fast: 10, slow: 30, quantity: .001 }, budget: "1000",
};
const common = { initial: "1000", start: wallet.time - 21 * 86400, end: wallet.time, interval: 14400, source: "local_synthetic" };
const best = {
  params: { ...spec.params, fast: 8 }, equity: [1000, 1030],
  stats: { return_pct: 3, drawdown_pct: 1.1, trades: 2, fees: "0.2", position: "0" },
};
const next = {
  params: spec.params, equity: [1000, 1005],
  stats: { return_pct: .5, drawdown_pct: .2, trades: 3, fees: "0.3", position: "0.001" },
};
const scan = { ...common, symbol: btc.symbol, rows: [best, next], in_sample: true };
let cache: QueryClient;
function renderPage(tab = "?tab=workshop") {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/strategies" + tab]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Strategies /></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  useAuth.getState().setToken("local-fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.get.mockImplementation(async (path: string) => {
    if (path.endsWith("/markets")) return { data: quotes };
    if (path.endsWith("/portfolio")) return { data: wallet };
    const period = { type: "integer", minimum: 1, maximum: 60, default: 10 };
    const quantity = { type: "number", minimum: .000001, maximum: 999999999 };
    return { data: { symbols: [btc.symbol], days: 21, interval: 14400, fee: "0.001", scan_limit: 24,
      templates: [{ id: "sma_cross", params: { fast: period, slow: { ...period, default: 30 }, quantity } }] } };
  });
  api.post.mockImplementation(async (path: string) => ({ data: path.endsWith("/scan")
    ? scan : { ...common, equity: next.equity, ...next.stats } }));
});

afterEach(() => {
  cleanup();
  cache.clear();
  useAuth.getState().logout();
  useLanguage.getState().set("zh");
  vi.resetAllMocks();
});

const set = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const button = (name: string) => screen.getByRole("button", { name });

it("compares one verified request, selects curves, and retests even the same parameters before starting", async () => {
  renderPage("");
  await screen.findByRole("button", { name: "启动模拟交易" });
  fireEvent.click(button("策略工坊"));
  expect(screen.getByRole("link", { name: /网格与定投/ })).toHaveAttribute("href", "/bots");
  expect(screen.getByText("样本内结果")).toBeVisible();
  set(/快线周期/, "8，10");
  fireEvent.click(button("扫描参数"));
  const [first] = await screen.findAllByRole("article");
  expect(within(first).getByText("+3.0000%")).toBeVisible();
  expect(api.post).toHaveBeenLastCalledWith("/exchange/strategies/scan", {
    ...spec, params: best.params, grid: { fast: [8, 10], slow: [30], quantity: [.001] },
  }, expect.anything());
  expect(screen.getByRole("img")).toHaveTextContent("1000/1030");
  set(/排序依据/, "drawdown_pct");
  const [second] = screen.getAllByRole("article");
  expect(within(second).getByText("+0.5000%")).toBeVisible();
  fireEvent.click(within(second).getByRole("button", { name: /查看权益曲线/ }));
  expect(screen.getByRole("img")).toHaveTextContent("1000/1005");
  fireEvent.click(within(second).getByRole("button", { name: "应用参数" }));
  expect(await screen.findByRole("button", { name: "启动模拟交易" })).toBeEnabled();
  expect(screen.getByLabelText(/快线周期/)).toHaveValue("10");
  expect(api.post).toHaveBeenCalledTimes(3);
  expect(api.post).toHaveBeenLastCalledWith("/exchange/strategies/backtest", spec, expect.anything());
});

it("rejects duplicate, invalid and oversized grids before dispatch and discards superseded rows", async () => {
  renderPage();
  const run = await screen.findByRole("button", { name: "扫描参数" });
  for (const invalid of ["8,8.0", "4,30", "1.2,3", "1,,3", "1", "1,-2"]) {
    set(/快线周期/, invalid);
    expect(run).toBeDisabled();
  }
  set(/快线周期/, "1,2,3,4,5");
  set(/慢线周期/, "6、7、8、9、10");
  expect(run).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("2 – 24");
  expect(api.post).not.toHaveBeenCalled();
  set(/快线周期/, "8,10");
  set(/慢线周期/, "30");
  let finish!: () => void;
  api.post.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve({ data: scan }); }));
  fireEvent.click(run);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  set(/策略预算/, "500");
  finish();
  await waitFor(() => expect(run).toBeEnabled());
  expect(screen.getByText("参数已更改，请重新扫描。")).toBeVisible();
  expect(screen.queryAllByRole("article")).toHaveLength(0);
});

it.each([["zh-TW", "掃描參數"], ["en", "Run scan"], ["ja", "スキャン開始"]] as const)(
  "renders localized workshop controls in %s", async (language, title) => {
    useLanguage.getState().set(language);
    renderPage();
    expect(await screen.findByRole("button", { name: title })).toBeEnabled();
  },
);
