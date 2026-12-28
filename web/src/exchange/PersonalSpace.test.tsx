import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { CsvButton } from "./CsvButton";
import { PersonalSpace } from "./PersonalSpace";

const api = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../api/client", () => ({ api }));
let client: QueryClient;

function usage(owner: string) {
  return { data: {
    id: "space-" + owner, owner_id: owner,
    resources: { streams: { used: 3, limit: 6 }, compute: { used: 1, limit: 2 }, exports: { used: 0, limit: 1 } },
    plans: { used: 4, limit: 10 }, orders: { per_second: 5, burst: 15 },
  } };
}
const space = (owner: string) => <QueryClientProvider client={client}>
  <PersonalSpace owner={owner} />
  <CsvButton report="orders" params={{}} />
</QueryClientProvider>;

beforeEach(() => {
  client = new QueryClient();
  useAuth.getState().setToken("first");
});
afterEach(() => {
  cleanup();
  client.clear();
  useAuth.getState().logout();
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

it("drops the previous owner's usage even if their refresh finishes after the next login", async () => {
  let finish!: (data: ReturnType<typeof usage>) => void;
  api.get.mockResolvedValueOnce(usage("first"))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(usage("second"));
  const { rerender } = render(space("first"));
  await screen.findByText("space-first");
  fireEvent.click(screen.getByRole("button", { name: "更新用量" }));
  expect(api.get).toHaveBeenCalledTimes(2);
  act(() => useAuth.getState().setToken("second"));
  rerender(space("second"));
  await screen.findByText("space-second");
  await act(async () => finish(usage("first")));
  expect(screen.queryByText("space-first")).toBeNull();
  expect(screen.getByText("space-second")).toBeTruthy();
  expect(screen.getByLabelText("私有行情连接").getAttribute("value")).toBe("3");
});

it("rejects a mismatched owner and lets the user retry without showing the wrong workspace", async () => {
  api.get.mockResolvedValueOnce(usage("other")).mockResolvedValueOnce(usage("first"));
  render(space("first"));
  expect((await screen.findByRole("alert")).textContent).toContain("无法读取当前账户用量");
  expect(screen.queryByText("space-other")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "更新用量" }));
  await screen.findByText("space-first");
});

it("does not save a late CSV under a new login and reports the next user's own export quota", async () => {
  let finish!: (data: { data: Blob }) => void;
  const create = vi.fn();
  vi.stubGlobal("URL", class extends URL { static createObjectURL = create; });
  api.get.mockResolvedValueOnce(usage("first"))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(usage("second"))
    .mockRejectedValueOnce({ isAxiosError: true, response: { status: 429 } });
  const { rerender } = render(space("first"));
  const download = () => fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  await screen.findByText("space-first");
  download();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  act(() => useAuth.getState().setToken("second"));
  rerender(space("second"));
  await screen.findByText("space-second");
  await act(async () => finish({ data: new Blob(["first"]) }));
  expect(create).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).toBeNull();
  download();
  expect((await screen.findByRole("alert")).textContent).toContain("导出额度已用完");
  expect(create).not.toHaveBeenCalled();
});
