import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TrialHome } from "./TrialHome";
import { TrialProvider, ModeRoute } from "./TrialProvider";
import { FAQ } from "./help";
import { quotes, wallet } from "./fixtures.testdata";
import { useLanguage } from "./language";
import { afterLogin } from "./routes";

const api = vi.hoisted(() => ({ get: vi.fn() }));
const venue = vi.hoisted(() => ({ signedIn: true, offline: false, sequence: 1 }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({
  useExchange: () => ({
    ...venue, snapshot: quotes,
    portfolio: venue.signedIn ? { ...wallet, sequence: venue.sequence } : undefined,
  }),
}));

const ready = { verified_at: 10, login_at: 20, funded_at: 30, first_order_at: null, grant: "12500", currency: "USDT" };
let cache: QueryClient;

const home = () => <QueryClientProvider client={cache}>
  <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><TrialHome /></MemoryRouter>
</QueryClientProvider>;

function publicTrial() {
  api.get.mockImplementation(async (url: string) => ({ data: url === "/auth/trial"
    ? { enabled: true, public_signup: true } : { ...ready, email_verified: false } }));
  return render(<QueryClientProvider client={cache}>
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <TrialProvider><ModeRoute><TrialHome /><FAQ /></ModeRoute></TrialProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  cache = new QueryClient();
  Object.assign(venue, { signedIn: true, offline: false, sequence: 1 });
  api.get.mockResolvedValue({ data: ready });
});
afterEach(() => {
  cleanup();
  cache.clear();
  vi.resetAllMocks();
  useLanguage.getState().set("zh");
});

it("keeps guest access read-only and defaults only trial visitors to the guided home", () => {
  venue.signedIn = false;
  render(home());
  expect(screen.getByRole("link", { name: "注册" })).toHaveAttribute("href", "/register");
  expect(screen.getByRole("link", { name: "登录" })).toHaveAttribute("href", "/login");
  expect(screen.queryByText("试用进度")).toBeNull();
  expect(screen.getByRole("link", { name: "先看订单示例" })).toHaveAttribute("href", "/trade/BTCUSDT#order");
  expect(api.get).not.toHaveBeenCalled();
  expect(afterLogin(undefined, false)).toBe("/trade/BTCUSDT");
  expect(afterLogin(undefined, true)).toBe("/");
  expect(afterLogin("//external.invalid", true)).toBe("/");
  expect(afterLogin("/support?feedback=1", true)).toBe("/support?feedback=1");
});

it.each([
  ["zh", "注册"], ["zh-TW", "註冊"], ["en", "Sign up"], ["ja", "登録"],
] as const)("explains public signup and the default practice grant for %s guests", async (language, label) => {
  useLanguage.getState().set(language);
  venue.signedIn = false;
  const { container } = publicTrial();
  expect(await screen.findByRole("link", { name: label })).toHaveAttribute("href", "/register");
  expect(container.querySelector(".trial-home")).toHaveTextContent("10,000");
  expect(container.querySelector(".faq")).toHaveTextContent("10,000");
  expect(container).not.toHaveTextContent(/邀请|邀請|招待|invit/i);
  if (language === "zh") {
    expect(screen.getByRole("heading", { name: "一个账户，连接全球市场" })).toBeVisible();
    expect(screen.getByRole("link", { name: "浏览市场" })).toHaveAttribute("href", "/markets");
    expect(container.querySelector(".trial-home")).not.toHaveTextContent("注册后首次打开钱包可获");
    expect(container.querySelector(".faq")).toHaveTextContent("逐笔跟单另需授权");
    expect(container.querySelector(".faq")).toHaveTextContent("在钱包查看可用余额和交易流水");
    expect(container.querySelector(".faq")).toHaveTextContent("真实充值、提现和交易所账户连接尚未开通");
    expect(container.querySelector(".faq")).not.toHaveTextContent(/Yahoo|本机|XGUSD/);
    expect(container.querySelector(".faq")).toHaveTextContent("合成行情");
  }
  expect(api.get).toHaveBeenCalledTimes(1);
});

it("hides onboarding steps but shows recovery and the actual account grant for a signed-in public customer", async () => {
  publicTrial();
  await screen.findByText("账户余额如何使用？");
  expect(screen.queryByRole("region", { name: "试用进度" })).toBeNull();
  expect(screen.queryByText("邮箱已验证")).toBeNull();
  expect(screen.getByRole("link", { name: "前往安全中心保存恢复码" })).toHaveAttribute("href", "/security");
  fireEvent.click(screen.getByText("账户余额如何使用？"));
  expect(screen.getByText(/首次打开钱包自动记入/)).toHaveTextContent("12,500 USDT");
});

it("guides an unfunded account to its wallet without claiming a credit or prompting an order", async () => {
  api.get.mockResolvedValueOnce({ data: { ...ready, funded_at: null } });
  render(home());
  expect(await screen.findByRole("link", { name: "我的钱包" })).toHaveAttribute("href", "/wallet");
  expect(screen.queryByText("可用余额")).toBeNull();
  expect(screen.queryByText("试试快捷交易")).toBeNull();
  expect(screen.getByRole("region", { name: "试用进度" })).toHaveTextContent("1 / 3");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith("/exchange/trial/progress", expect.anything());
});

it("distinguishes successful manual signup from a verified email", async () => {
  api.get.mockResolvedValueOnce({ data: { ...ready, email_verified: false } });
  render(home());
  expect(await screen.findByText("完成注册")).toBeVisible();
  expect(screen.queryByText("邮箱已验证")).toBeNull();
});

it("shows the grant separately from spendable funds and refreshes after a ledger change", async () => {
  const view = render(home());
  expect(await screen.findByRole("link", { name: "试试快捷交易" })).toHaveAttribute("href", "/quick/BTCUSDT");
  expect(screen.getByRole("link", { name: /可用余额/ })).toHaveTextContent("9,200.00 USDT");
  fireEvent.click(screen.getByText("账户余额如何使用？"));
  expect(screen.getByText(/首次打开钱包自动记入/)).toHaveTextContent("12,500 USDT");
  expect(screen.getByRole("link", { name: "意见反馈" })).toHaveAttribute("href", "/support?feedback=1");
  expect(screen.getByRole("region", { name: "试用进度" })).toHaveTextContent("2 / 3");
  api.get.mockResolvedValue({ data: { ...ready, first_order_at: 40 } });
  venue.sequence = 2;
  view.rerender(home());
  expect(await screen.findByRole("link", { name: "查看订单记录" })).toHaveAttribute("href", "/orders");
  expect(screen.getByRole("region", { name: "试用进度" })).toHaveTextContent("3 / 3");
  expect(screen.queryByText("试试快捷交易")).toBeNull();
  expect(screen.getByText(/可能还在等待成交/)).toBeVisible();
  expect(api.get).toHaveBeenCalledTimes(2);
});

it("does not infer a first order from incomplete or stale milestones", async () => {
  api.get.mockResolvedValueOnce({ data: { ...ready, first_order_at: undefined } });
  const view = render(home());
  expect(await screen.findByText("暂时无法加载账户信息")).toBeVisible();
  expect(screen.queryByText("试试快捷交易")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  expect(await screen.findByText("试试快捷交易")).toBeVisible();
  venue.offline = true;
  view.rerender(home());
  expect(screen.queryByText("可用余额")).toBeNull();
  expect(screen.getByText("暂时无法加载账户信息")).toBeVisible();
});

it.each([
  ["en", "Trial progress"],
  ["zh-TW", "試用進度"],
  ["ja", "体験の進捗"],
] as const)("localizes the onboarding progress in %s", async (language, name) => {
  useLanguage.getState().set(language);
  render(home());
  expect(await screen.findByRole("region", { name })).toHaveTextContent("2 / 3");
});
