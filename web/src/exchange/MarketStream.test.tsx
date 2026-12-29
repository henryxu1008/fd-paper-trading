import { gzipSync } from "node:zlib";
import { DecompressionStream } from "node:stream/web";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../store/auth";
import { ExchangeProvider, useExchange } from "./data";
import { quotes, wallet } from "./fixtures.testdata";

// Hold HTTP open so only the subscription can update the cache.
vi.mock("../api/client", () => ({ api: { get: () => new Promise(() => {}) } }));

let client: QueryClient;
let socket: Socket;

class Socket {
  binaryType = "blob";
  send = vi.fn();
  onopen!: () => void;
  onmessage!: (event: { data: string | ArrayBuffer }) => Promise<void>;
  onclose!: (event: { code: number }) => void;
  constructor() { socket = this; }
  close = vi.fn(() => this.onclose({ code: 1000 }));
  hello() {
    this.onopen();
    return JSON.parse(this.send.mock.calls[0][0]);
  }
  push(data: string | ArrayBuffer) { return this.onmessage({ data }); }
}

const frame = (time: number) => JSON.stringify({ market: { ...quotes, time } });
const zipped = (time: number) => Uint8Array.from(gzipSync(frame(time))).buffer;

function Status() {
  const { snapshot, streaming } = useExchange();
  return <output>{snapshot?.time}/{String(streaming)}</output>;
}

function mount() {
  return render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={["/trade/BTCUSDT"]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <ExchangeProvider><Status /></ExchangeProvider>
    </MemoryRouter>
  </QueryClientProvider>);
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  useAuth.getState().logout();
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("DecompressionStream", DecompressionStream);
});
afterEach(() => {
  cleanup();
  client.clear();
  useAuth.getState().logout();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("negotiates gzip for a public market while accepting both old text and binary snapshots", async () => {
  mount();
  expect(socket.hello()).toEqual({ type: "subscribe", token: null, delta: true, encoding: "gzip" });
  expect(socket.binaryType).toBe("arraybuffer");
  await act(async () => socket.push(frame(100)));
  await screen.findByText("100/true");
  await act(async () => socket.push(zipped(101)));
  await screen.findByText("101/true");
  await act(async () => socket.push(frame(99)));
  expect(screen.getByText("101/true")).toBeVisible();
  expect(client.getQueryData(["exchange", "portfolio"])).toBeUndefined();
});

it("keeps the original hello on unsupported browsers and private streams, including deltas", async () => {
  vi.stubGlobal("DecompressionStream", undefined);
  mount();
  expect(socket.hello()).toEqual({ type: "subscribe", token: null, delta: true });
  await act(async () => socket.push(frame(100)));
  await screen.findByText("100/true");
  vi.stubGlobal("DecompressionStream", DecompressionStream);
  act(() => useAuth.getState().setToken("account"));
  expect(socket.hello()).toEqual({ type: "subscribe", token: "account", delta: true });
  expect(socket.binaryType).toBe("blob");
  const account = { ...wallet, sequence: 1 };
  const { history, ...delta } = account;
  await act(async () => socket.push(JSON.stringify({ market: { ...quotes, time: 101 }, account })));
  await act(async () => socket.push(JSON.stringify({ market: { ...quotes, time: 102 }, account_delta: delta })));
  await screen.findByText("102/true");
  expect(client.getQueryData(["exchange", "portfolio"])).toMatchObject({ history, sequence: 1 });
  await act(async () => socket.push(zipped(103)));
  expect(socket.close).toHaveBeenCalledOnce();
});

it("runs one decoder at a time and retains only the latest waiting public frame", async () => {
  mount();
  socket.hello();
  const writes = vi.spyOn(client, "setQueryData");
  const reads = vi.spyOn(Response.prototype, "text");
  await act(async () => {
    const first = socket.push(zipped(101));
    // A malformed superseded frame must never reach the decoder.
    void socket.push(new ArrayBuffer(2));
    void socket.push(frame(103));
    void socket.push(zipped(104));
    expect(reads).toHaveBeenCalledTimes(1);
    await first;
  });
  await screen.findByText("104/true");
  expect(writes.mock.calls.map(([, value]) => (value as { time: number }).time)).toEqual([101, 104]);
  expect(reads).toHaveBeenCalledTimes(2);
  expect(socket.close).not.toHaveBeenCalled();
});

it.each(["close", "sign-in", "unmount"])("discards pending decompression after %s", async action => {
  const view = mount();
  socket.hello();
  const writes = vi.spyOn(client, "setQueryData");
  // Delay the final continuation even after the stream itself has drained.
  let resolve!: (value: string) => void;
  vi.spyOn(Response.prototype, "text").mockImplementationOnce(() => new Promise(r => { resolve = r; }));
  const first = socket.push(zipped(101));
  void socket.push(frame(102));
  if (action === "close") act(() => socket.onclose({ code: 1006 }));
  if (action === "sign-in") act(() => useAuth.getState().setToken("other"));
  if (action === "unmount") view.unmount();
  await act(async () => {
    resolve(frame(101));
    await first;
  });
  expect(writes).not.toHaveBeenCalled();
});

it.each(["decode", "hello"])("falls back to plain JSON after a %s failure", async failure => {
  vi.useFakeTimers();
  mount();
  const first = socket;
  expect(first.hello().encoding).toBe("gzip");
  if (failure === "decode") await act(async () => first.push(new ArrayBuffer(4)));
  else act(() => first.onclose({ code: 4400 }));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(socket).not.toBe(first);
  expect(socket.hello()).toEqual({ type: "subscribe", token: null, delta: true });
  await act(async () => socket.push(frame(105)));
  expect(client.getQueryData(["exchange", "markets", "BTCUSDT", "1m", "/trade/btcusdt", 0])).toMatchObject({ time: 105 });
});
