import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { quotes, wallet } from "./fixtures.testdata";
import Assistant from "./Assistant";
import type { Answer } from "./AssistantAnswer";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
let owner = wallet.user.id;
vi.mock("./data", () => ({
  useExchange: () => ({ signedIn: true, snapshot: quotes, portfolio: { ...wallet, user: { ...wallet.user, id: owner } } }),
}));
let cache: QueryClient;
const answer: Answer = {
  at: quotes.time, intent: "market", engine: "local", source: "local_synthetic", symbol: "BTCUSDT",
  findings: ["down"], facts: [{ key: "change_pct", value: "-2.5", unit: "%" }], draft: null,
  citations: [{ source: "market", at: quotes.time, start: null, provider: "local_synthetic" }],
};

function Page() {
  return <QueryClientProvider client={cache}><MemoryRouter><Assistant /></MemoryRouter></QueryClientProvider>;
}
function ask(text: string) {
  fireEvent.change(screen.getByLabelText("你的问题"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "提问" }));
}

beforeEach(() => {
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  owner = wallet.user.id;
  api.get.mockImplementation(async (url: string) => ({ data: url.endsWith("/strategies")
    ? { templates: [{ id: "dca" }] } : { model_available: true } }));
  api.post.mockResolvedValue({ data: answer });
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 1);
});
afterEach(() => {
  cleanup();
  cache.clear();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

it("uses offline classification by default, formats signed data once and explains fallback", async () => {
  render(<Page />);
  const toggle = await screen.findByRole("checkbox");
  expect(toggle).not.toBeChecked();
  ask("比特币行情");
  await screen.findByText("价格下跌 2.5%。");
  expect(screen.getByText("-2.5%")).toBeVisible();
  expect(api.post.mock.calls[0][1]).toEqual({ symbol: "BTCUSDT", question: "比特币行情", use_model: false });
  expect(screen.getByRole("link", { name: /本机合成/ })).toHaveAttribute("href", "/trade/BTCUSDT");
  fireEvent.click(toggle);
  api.post.mockResolvedValueOnce({ data: { ...answer, engine: "fallback" } });
  fireEvent.click(screen.getByRole("button", { name: "重新分析" }));
  await screen.findByText(/已改用离线分析/);
  expect(api.post.mock.calls[1][1].use_model).toBe(true);
});

it("clears private questions and aborts the previous owner's request on account change", async () => {
  const screenView = render(<Page />);
  ask("个人记录");
  await screen.findByRole("article");
  api.post.mockReturnValueOnce(new Promise(() => {}));
  ask("仅自己可见");
  const signal = api.post.mock.calls[1][2].signal;
  owner = "other";
  screenView.rerender(<Page />);
  expect(signal.aborted).toBe(true);
  expect(screen.queryByText(/个人记录/)).toBeNull();
  expect(screen.getByLabelText("你的问题")).toHaveValue("");
  expect(JSON.stringify(cache.getQueryCache().getAll().map(q => q.queryKey))).not.toContain("个人记录");
});

it("only fills a template example and preserves the question for a manual retry", async () => {
  render(<Page />);
  fireEvent.click(await screen.findByRole("button", { name: "定期买入" }));
  expect(api.post).not.toHaveBeenCalled();
  const text = "生成 DCA 6 策略，预算 1000 USDT";
  expect(screen.getByLabelText("你的问题")).toHaveValue(text);
  api.post.mockRejectedValueOnce({ response: { data: { error: { code: "rate_limited" } } } });
  fireEvent.click(screen.getByRole("button", { name: "提问" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("请求过于频繁");
  expect(screen.getByLabelText("你的问题")).toHaveValue(text);
  expect(api.post).toHaveBeenCalledTimes(1);
});
