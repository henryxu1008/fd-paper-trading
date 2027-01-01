import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { wallet } from "./fixtures.testdata";
import { FloatingSupport } from "./FloatingSupport";
import FundingCenter from "./FundingCenter";
import Support from "./Support";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
vi.mock("./data", () => ({ useExchange: () => ({ signedIn: true, portfolio: wallet }) }));

const ticket = { id: 7, title: "My ticket", category: "assets", state: "open", updated: 10, assigned: false, mine: false };
const thread = "/exchange/support/7";
const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });

function page(ids: number[], more = false, assigned = false) {
  return { data: { ...ticket, assigned, more, messages: ids.map(id => ({ id, time: id, text: "Post " + id, staff: false })) } };
}

async function open(read: (params: { before?: number; after?: number }) => ReturnType<typeof page>) {
  api.get.mockImplementation(async (path, { params }) => {
    if (path === "/exchange/support") return { data: { items: [ticket], more: false } };
    if (path === thread) return read(params);
    throw new Error(path);
  });
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/support"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <Support />
    </MemoryRouter>
  </QueryClientProvider>);
  fireEvent.click(await screen.findByText(ticket.title));
  return screen.findByRole("log");
}

const poll = () => act(async () => {
  await cache.refetchQueries({ queryKey: ["exchange", "portfolio", "support", wallet.user.id, false, ticket.id] });
});

afterEach(() => {
  cleanup();
  cache.clear();
  vi.resetAllMocks();
});

it("opens deposit chat over the funding page and retains the conversation when collapsed", async () => {
  const title = "USDT · 充值咨询";
  const own = { id: 1, time: 10, text: "我想了解充值方式", staff: false };
  const reply = { id: 2, time: 12, text: "当前充值尚未开通。", staff: true };
  let replied = false;
  api.get.mockImplementation(async (path, config) => {
    if (path === "/exchange/funding/real") return { data: { enabled: false, trading: false } };
    if (path === "/exchange/funding/nile") return { data: { enabled: false } };
    if (path === "/exchange/support") return { data: { items: [], more: false } };
    if (path === thread) return { data: {
      ...ticket, title, more: false, messages: config.params?.after ? (replied ? [reply] : []) : [own],
    } };
    throw new Error(path);
  });
  api.post.mockResolvedValue({ data: { ...ticket, title, more: false, messages: [own] } });
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/funding?service=deposit"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <FloatingSupport>
        <Link to="/markets">测试行情页</Link>
        <Routes><Route path="/funding" element={<FundingCenter />} /><Route path="/markets" element={<h1>市场行情</h1>} /></Routes>
      </FloatingSupport>
    </MemoryRouter>
  </QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "联系充值客服" }));
  expect(await screen.findByRole("dialog", { name: "在线客服" })).toBeVisible();
  expect(screen.queryByText(/没有可用的充值地址|请发送你的充值问题/)).toBeNull();
  expect(screen.getByRole("heading", { name: "资金中心" })).toBeVisible();
  expect(screen.queryByLabelText("问题分类")).toBeNull();
  expect(screen.queryByLabelText("工单标题")).toBeNull();
  const send = await screen.findByRole("button", { name: "发送" });
  expect(send).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("输入消息"), { target: { value: own.text } });
  fireEvent.click(send);
  await waitFor(() => expect(within(screen.getByRole("log")).getByText(own.text)).toBeVisible());
  expect(api.post).toHaveBeenCalledWith("/exchange/support", expect.objectContaining({ text: own.text, title, category: "assets" }), expect.anything());
  replied = true;
  await poll();
  expect(await screen.findByText(reply.text)).toBeVisible();
  fireEvent.click(screen.getByRole("link", { name: "测试行情页" }));
  expect(screen.getByRole("heading", { name: "市场行情" })).toBeVisible();
  expect(within(screen.getByRole("dialog", { name: "在线客服" })).getByText(reply.text)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "关闭客服" }));
  expect(screen.queryByRole("dialog", { name: "在线客服" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "在线客服" }));
  expect(within(screen.getByRole("dialog", { name: "在线客服" })).getByText(reply.text)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
});

it("prepends older pages without jumping, catches up in order and applies status-only polling", async () => {
  const log = await open(({ before, after }) => {
    if (before === 5) return page([1, 3]);
    if (after === 7) return page([9], true);
    if (after === 9) return page([12]);
    if (after === 12) return page([], false, true);
    return page([5, 7], true);
  });
  Object.defineProperty(log, "scrollHeight", { get: () => log.querySelectorAll("small").length * 100 });
  log.scrollTop = 10;
  fireEvent.scroll(log);
  fireEvent.click(screen.getByRole("button", { name: "加载更早的消息" }));
  await screen.findByText("Post 1");
  expect(log.scrollTop).toBe(210);
  expect(screen.queryByRole("button", { name: "加载更早的消息" })).toBeNull();
  await poll();
  await screen.findByText("Post 12");
  expect(log.scrollTop).toBe(210);
  await poll();
  await screen.findByText(/已接单/);
  expect(within(log).getAllByText(/^Post/).map(el => el.textContent)).toEqual(
    [1, 3, 5, 7, 9, 12].map(id => "Post " + id),
  );
});

it("keeps loaded history and merges a reply once if a poll already saw it", async () => {
  const log = await open(({ after }) => after === 5 ? page([8]) : page([1, 5], true));
  let finish!: (value: ReturnType<typeof page>) => void;
  api.post.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  fireEvent.change(screen.getByLabelText("回复内容"), { target: { value: "Post 8" } });
  fireEvent.click(screen.getByRole("button", { name: "发送" }));
  expect(api.post).toHaveBeenCalledWith(thread, expect.objectContaining({ action: "reply", text: "Post 8" }),
    expect.objectContaining({ params: { staff: false, after: 5 } }));
  await poll();
  // The pending draft has the same text. Wait for the poll to update the log
  // before resolving the POST so the test actually exercises both deliveries.
  await within(log).findByText("Post 8");
  expect(screen.getByLabelText("回复内容")).toHaveValue("Post 8");
  finish(page([8]));
  await waitFor(() => expect(screen.getByLabelText("回复内容")).toHaveValue(""));
  expect(within(log).getAllByText("Post 8")).toHaveLength(1);
  expect(within(log).getByText("Post 1")).toBeVisible();
  expect(screen.getByRole("button", { name: "加载更早的消息" })).toBeEnabled();
});
