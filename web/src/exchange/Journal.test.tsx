import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { ExchangeProvider } from "./data";
import { quotes, wallet } from "./fixtures.testdata";
import Journal from "./Journal";
import { JournalDialog } from "./JournalEntry";

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), delete: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
const showModal = HTMLDialogElement.prototype.showModal;
let cache: QueryClient;
const entry = {
  order_id: "parent", symbol: "BTCUSDT", product: "spot", side: "BUY", status: "PARTIAL", created_at: wallet.time,
  realized_pnl: null, version: "v1", emotion: "calm", notes: "原始复盘", tags: ["突破"], rating: 4, updated_at: wallet.time,
};
const stats = { count: 1, settled: 0, realized_pnl: null, avg_rating: "4" };
const result = {
  items: [entry], summary: stats, before: 31, by_emotion: [{ ...stats, emotion: "calm" }], by_tag: [{ ...stats, tag: "突破" }],
};
const uri = "/exchange/journal/parent";
const button = (name: string) => screen.getByRole("button", { name });

function editor() {
  const close = vi.fn();
  render(<QueryClientProvider client={cache}>
    <JournalDialog owner={wallet.user.id} orderId="parent" close={close} />
  </QueryClientProvider>);
  return close;
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  useAuth.getState().setToken("fixture");
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.get.mockImplementation(async (url: string) => {
    if (url.endsWith("/markets")) return { data: quotes };
    if (url.endsWith("/portfolio")) return { data: wallet };
    return { data: entry };
  });
  api.post.mockResolvedValue({ data: result });
});

afterEach(() => {
  cleanup();
  cache.clear();
  HTMLDialogElement.prototype.showModal = showModal;
  useAuth.getState().logout();
  vi.resetAllMocks();
});

it.each(["loading", "editing"])("dismisses the dialog while %s without passing a DOM event as a journal result", async phase => {
  if (phase === "loading") api.get.mockReturnValueOnce(new Promise(() => {}));
  const close = editor();
  if (phase === "editing") await screen.findByLabelText("复盘笔记");
  fireEvent(screen.getByRole("dialog"), new Event("close"));
  expect(close).toHaveBeenCalledTimes(1);
  expect(close).toHaveBeenCalledWith();
  expect(api.put).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});

it("keeps a conflicting draft and requires comparing the new version before resubmission", async () => {
  api.put.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } });
  const close = editor();
  const draft = await screen.findByLabelText("复盘笔记");
  fireEvent.change(draft, { target: { value: "自己的草稿" } });
  fireEvent.click(button("保存日志"));
  expect(await screen.findByRole("alert")).toHaveTextContent("已保留当前草稿");
  expect(screen.queryByRole("button", { name: "保存日志" })).toBeNull();
  expect(close).not.toHaveBeenCalled();
  api.get.mockResolvedValueOnce({ data: { ...entry, version: "v2", notes: "另一设备的更新" } });
  fireEvent.click(button("查看最新记录"));
  expect(await screen.findByText("另一设备的更新")).toBeVisible();
  expect(draft).toHaveValue("自己的草稿");
  fireEvent.click(button("已核对，继续编辑草稿"));
  expect(api.put).toHaveBeenCalledTimes(1);
  fireEvent.click(button("保存日志"));
  await waitFor(() => expect(close).toHaveBeenCalledWith("saved"));
  for (const [n, version] of [[1, "v1"], [2, "v2"]] as const) {
    expect(api.put).toHaveBeenNthCalledWith(n, uri, {
      version, notes: "自己的草稿", rating: 4, emotion: "calm", tags: ["突破"],
    }, expect.anything());
  }
});

it("normalizes tags before validating duplicates and sends explicit null for a new entry", async () => {
  api.get.mockResolvedValueOnce({ data: { ...entry, notes: "", rating: null, tags: [], emotion: null, version: null } });
  const close = editor();
  fireEvent.change(await screen.findByLabelText("复盘笔记"), { target: { value: "  突破  " } });
  fireEvent.change(screen.getByRole("combobox", { name: "交易情绪" }), { target: { value: "anxious" } });
  fireEvent.change(screen.getByRole("combobox", { name: "执行评分" }), { target: { value: "2" } });
  const tags = screen.getByLabelText("复盘标签");
  fireEvent.change(tags, { target: { value: "Ａ，A" } });
  fireEvent.click(button("保存日志"));
  expect(screen.getByRole("alert")).toHaveTextContent("不同的标签");
  expect(api.put).not.toHaveBeenCalled();
  fireEvent.change(tags, { target: { value: " Ａ、回调 " } });
  fireEvent.click(button("保存日志"));
  await waitFor(() => expect(close).toHaveBeenCalledWith("saved"));
  expect(api.put).toHaveBeenCalledWith(uri, {
    version: null, notes: "突破", rating: 2, emotion: "anxious", tags: ["A", "回调"],
  }, expect.anything());
});

it("requires a second click to delete and never retries deletion after a conflict", async () => {
  api.delete.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } });
  const close = editor();
  fireEvent.click(await screen.findByRole("button", { name: "删除日志" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(button("确认删除日志"));
  expect(await screen.findByRole("alert")).toHaveTextContent("已保留当前草稿");
  expect(api.delete).toHaveBeenCalledWith(uri, { params: { version: "v1" }, timeout: 12000 });
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(close).not.toHaveBeenCalled();
});

it("keeps private filters out of links, disables export of stale filters and excludes the page cursor from CSV", async () => {
  render(<QueryClientProvider client={cache}>
    <MemoryRouter initialEntries={["/journal?symbol=BTCUSDT&product=spot"]}>
      <ExchangeProvider><Journal /></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
  await screen.findByText("原始复盘");
  const tag = screen.getByLabelText("指定标签");
  fireEvent.change(tag, { target: { value: "回调，突破" } });
  fireEvent.click(button("应用筛选"));
  expect(screen.getByRole("alert")).toHaveTextContent("单个标签");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.change(tag, { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("搜索笔记或标签"), { target: { value: "私密记录" } });
  expect(button("导出 CSV")).toBeDisabled();
  fireEvent.click(button("应用筛选"));
  const expected = { q: "私密记录", symbol: "BTCUSDT", product: "spot" };
  fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
  expect(await screen.findByRole("button", { name: "上一页" })).toBeVisible();
  expect(api.post).toHaveBeenCalledWith("/exchange/journal/search", { ...expected, before: 31 }, expect.anything());
  expect(screen.getByRole("link", { name: "订单中心" })).toHaveAttribute("href", "/orders?symbol=BTCUSDT&product=spot");
  api.post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 422 } });
  fireEvent.click(button("导出 CSV"));
  expect(await screen.findByRole("alert")).toHaveTextContent("10,000");
  expect(api.post).toHaveBeenCalledWith("/exchange/journal/export", expected, expect.objectContaining({ responseType: "blob" }));
});
