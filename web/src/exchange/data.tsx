import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { replaceEqualDeep, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { isAxiosError } from "axios";
import { IconX } from "@tabler/icons-react";
import { api } from "../api/client";
import { acceptsTicket, tradeSymbol } from "./routes";
import { latestMarket, matchesMarket, useQuoteClock } from "./marketSnapshot";
export { latestMarket } from "./marketSnapshot";
import { backoffDelay } from "../realtime/useRealtime";
import { useAuth } from "../store/auth";
import { localError, useT } from "./language";
import { automationEvent } from "./strategyLabels";
import { PendingResult } from "./PendingResult";
import { canCoordinate, exclusive, isCurrent, release, reserve, useReceipt, validResult, type Receipt } from "./pendingCommand";
import { useVenueConnection } from "./connection";
import { intervals, type Action, type Interval, type Portfolio, type Result, type Snapshot } from "./types";

const base = "/exchange";
const walletKey = ["exchange", "portfolio"];
interface ExchangeData {
  bookVersion: number;
  awaiting: ReturnType<typeof useVenueConnection>["link"]["awaiting"];
  streaming: boolean;
  hidden: boolean;
  offline: boolean;
  snapshot?: Snapshot;
  timeframe: Interval;
  portfolio?: Portfolio;
  signedIn: boolean;
  stale: boolean;
  marketFailed: boolean;
  missingPair: boolean;
  walletFailed: boolean;
  unavailable: boolean;
  busy: boolean;
  checking: boolean;
  actionError?: string;
  placed?: Result;
  syncingAccount?: { order?: Result };
  // Only a rejected command may keep an editable confirmation form. An
  // ambiguous POST hands off to PendingResult, even if another tab resolves it.
  run: (action: Action) => Promise<"confirmed" | "pending" | "rejected">;
  refresh: () => void;
  resetBook: () => void;
}

const Context = createContext<ExchangeData | null>(null);
export function useExchange() {
  const state = useContext(Context);
  if (!state) throw new Error("Missing exchange provider");
  return state;
}

async function send(request_id: string, action: Action) {
  const url = action.action === "asset" ? "/assets" :
    action.action === "strategy_start" ? "/strategies" :
    action.action === "strategy_portfolio" ? "/strategies/portfolio" :
    action.action === "bot_start" ? "/bots" :
    action.action === "strategy_publish" ? "/strategies/" + encodeURIComponent(action.id) + "/publish" :
    action.action === "strategy_unpublish" ? "/strategies/" + encodeURIComponent(action.id) + "/unpublish" :
    action.action === "fill_copy" ? "/fill-channels/" + encodeURIComponent(action.id) + "/copy" :
    action.action === "trader_copy" ? "/traders/" + encodeURIComponent(action.id) + "/copy" :
    action.action === "copy_start" ? "/copies" : action.action === "copy_control" ? "/copies/" + encodeURIComponent(action.id) :
    action.action === "place" ? "/orders" : "/orders/" + encodeURIComponent(action.id) + "/" + action.action;
  const payload = action.action === "place" ? action.order :
    Object.fromEntries(Object.entries(action).filter(([k]) => k !== "action" && k !== "id"));
  return (await api.post<Result>(base + url, { ...payload, request_id }, { timeout: 10000 })).data;
}

export function latestAccount(current: Portfolio | undefined, next: Portfolio) {
  if (!current || next.user.id !== current.user.id) return next;
  const diff = (next.sequence ?? 0) - (current.sequence ?? 0);
  const [latest, other] = diff < 0 || (!diff && next.time < current.time) ? [current, next] : [next, current];
  // Reads, preferences and balance changes advance three independent clocks.
  const a = latest.inbox, b = other.inbox;
  if (!a || !b) return !a && b ? { ...latest, inbox: b } : latest;
  const prefsNewer = (b.preferences?.revision ?? -1) > (a.preferences?.revision ?? -1);
  const delta = (b.generation ?? -1) - (a.generation ?? -1);
  if (!delta) return prefsNewer ? { ...latest, inbox: b } : latest;
  const messages = delta > 0 ? b : a;
  const preferences = prefsNewer ? b.preferences : a.preferences;
  // Arrival is filtered by both message state and preferences. Never revive
  // an already read message or notify from a superseded policy.
  const arrival = messages.preferences?.revision === preferences?.revision ? messages.arrival : null;
  return { ...latest, inbox: { ...messages, alerts: a.alerts, preferences, arrival } };
}

type MarketKey = readonly ["exchange", "markets", string | undefined, Interval, string, number];
type StreamFrame = {
  market?: Snapshot;
  market_gzip?: string;
  account?: Portfolio;
  account_delta?: Omit<Portfolio, "history">;
};

async function inflateMarket(bytes: ArrayBuffer, signal: AbortSignal) {
  const compressed = new Response(bytes).body!;
  const json = compressed.pipeThrough(new DecompressionStream("gzip"), { signal });
  return new Response(json).text();
}

async function privateMarket(frame: StreamFrame, signal: AbortSignal): Promise<Snapshot> {
  // The compressed part is exactly a public snapshot. Never merge decoded
  // keys into the outer envelope, which owns the authenticated account data.
  const encoded = frame.market_gzip;
  const update = frame.account ?? frame.account_delta;
  if (!encoded || typeof encoded !== "string" || Object.keys(frame).length !== 2 ||
      !update?.user?.id || !Number.isSafeInteger(update.sequence) ||
      (frame.account ? !Array.isArray(frame.account.history?.entries) : "history" in update)) {
    throw new Error("Invalid market envelope");
  }
  const binary = atob(encoded);
  if (btoa(binary) !== encoded) throw new Error("Invalid market encoding");
  const bytes = Uint8Array.from(binary, ch => ch.charCodeAt(0));
  const payload = JSON.parse(await inflateMarket(bytes.buffer, signal));
  if (Object.keys(payload).length !== 1 || !Array.isArray(payload.market?.markets)) {
    throw new Error("Invalid public snapshot");
  }
  return payload.market;
}

function useStream(key: MarketKey, token: string | null,
                   link: ReturnType<typeof useVenueConnection>["link"], current: () => boolean) {
  const [, , symbol, timeframe] = key;
  const [streaming, setStreaming] = useState(false);
  const cache = useQueryClient();
  useEffect(() => {
    setStreaming(false);
    if (link.offline || typeof WebSocket === "undefined") return;
    const url = new URL("/api/v1/exchange/stream", window.location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    url.searchParams.set("timeframe", timeframe);
    if (symbol) url.searchParams.set("symbol", symbol);
    let stop: (() => void) | undefined;
    let gzip = typeof DecompressionStream === "function" && typeof Response === "function" &&
      (token === null || (typeof atob === "function" && typeof btoa === "function"));
    let retry: number | undefined;
    let watchdog: number | undefined;
    let attempts = 0;
    let disposed = false;
    const connect = () => {
      const ws = new WebSocket(url);
      const encoding = gzip ? (token === null ? "gzip" : "market-gzip") : undefined;
      if (encoding === "gzip") ws.binaryType = "arraybuffer";
      const connection = new AbortController();
      const active = () => !disposed && !connection.signal.aborted && useAuth.getState().token === token &&
        (document.hidden || current());
      const close = () => {
        connection.abort();
        ws.close();
      };
      stop = close;
      function heartbeat() {
        window.clearTimeout(watchdog);
        watchdog = window.setTimeout(() => {
          if (decoding) gzip = false;
          setStreaming(false);
          close();
        }, 6000);
      }
      heartbeat();
      ws.onopen = () => {
        if (active()) ws.send(JSON.stringify({ type: "subscribe", token, delta: true, encoding }));
      };
      function apply(frame: StreamFrame) {
        if (token && frame.account_delta) {
          const old = cache.getQueryData<Portfolio>(walletKey);
          const delta = frame.account_delta;
          // A newer HTTP result can win the race against an older socket
          // frame. Never splice a ledger onto a different account or sequence.
          if (!old || old.user.id !== delta.user.id || old.sequence !== delta.sequence) {
            if (!old || old.user.id !== delta.user.id || (old.sequence ?? 0) < (delta.sequence ?? 0)) close();
            return;
          }
          frame.account = { ...delta, history: old.history };
        }
        if (!frame.market || !matchesMarket(frame.market, symbol, timeframe) || (token && !frame.account)) return;
        heartbeat();
        attempts = 0;
        cache.setQueryData<Snapshot>(key, frame.market);
        if (token && frame.account) cache.setQueryData<Portfolio>(walletKey, frame.account);
        setStreaming(true);
      }

      // Public snapshots can supersede one another. Private deltas depend
      // on the preceding full frame, so decode those strictly in order.
      let decoding = false;
      const waiting: (string | ArrayBuffer)[] = [];
      function read(data: string | ArrayBuffer): StreamFrame | Promise<StreamFrame> {
        if (typeof data === "string") {
          const frame: StreamFrame = JSON.parse(data);
          if (!("market_gzip" in frame)) return frame;
          if (encoding !== "market-gzip") throw new Error("Unexpected compressed market");
          return privateMarket(frame, connection.signal).then(market => ({ ...frame, market }));
        }
        if (encoding !== "gzip") throw new Error("Unexpected binary frame");
        return inflateMarket(data, connection.signal).then(text => JSON.parse(text));
      }
      async function decode(pending: Promise<StreamFrame>) {
        decoding = true;
        try {
          for (;;) {
            const frame = await pending;
            if (!active()) return;
            apply(frame);
            if (!active() || !waiting.length) return;
            pending = Promise.resolve(read(waiting.shift()!));
          }
        } catch {
          if (!active()) return;
          gzip = false;
          close();
        } finally {
          decoding = false;
          waiting.length = 0;
        }
      }
      ws.onmessage = ({ data }) => {
        if (!active()) return;
        if (!decoding) {
          // Legacy text is ready synchronously. Only a compressed frame
          // creates asynchronous work and queues subsequent messages.
          try {
            const frame = read(data);
            if (frame instanceof Promise) return decode(frame);
            return apply(frame);
          } catch {
            gzip = false;
            close();
            return;
          }
        }
        if (!token) waiting.length = 0;
        if (waiting.length >= 4) {
          // Restart from a fresh full account instead of skipping a delta.
          gzip = false;
          close();
          return;
        }
        waiting.push(data);
      };
      ws.onclose = event => {
        connection.abort();
        waiting.length = 0;
        if (disposed || stop !== close) return;
        stop = undefined;
        setStreaming(false);
        window.clearTimeout(watchdog);
        if (event.code === 4401) {
          void cache.invalidateQueries({ queryKey: walletKey });
        } else if (event.code !== 4400 || encoding) {
          // An older server can reject an unknown hello field. Retry once
          // with its original text protocol, just as for an unreadable frame.
          if (event.code === 4400) gzip = false;
          // Over-quota tabs retain HTTP polling. Give closed tabs time to
          // release a stream instead of retrying the subscription in a loop.
          retry = window.setTimeout(connect, event.code === 4429 ? 30000 : backoffDelay(attempts++));
        }
      };
    };
    connect();
    return () => {
      disposed = true;
      window.clearTimeout(retry);
      window.clearTimeout(watchdog);
      stop?.();
    };
  }, [cache, key, symbol, timeframe, token, link, current]);
  return streaming;
}

export function ExchangeProvider({ children }: { children: ReactNode }) {
  const t = useT();
  const token = useAuth(s => s.token);
  const client = useQueryClient();
  const [params] = useSearchParams();
  const { pathname, key: pageKey } = useLocation();
  const symbol = tradeSymbol(pathname);
  const timeframe: Interval = intervals.find(tf => tf === params.get("tf")) ?? "1m";
  const { link, current, hidden } = useVenueConnection();
  const [bookVersion, setBookVersion] = useState(0);
  const instrument = symbol ? pathname.toLowerCase().replace(/\/$/, "") : "";
  const key = useMemo<MarketKey>(() =>
    ["exchange", "markets", symbol, timeframe, instrument, bookVersion], [symbol, timeframe, instrument, bookVersion]);
  const streaming = useStream(key, token, link, current);
  const syncing = link.offline || link.awaiting(key);
  const walletSyncing = link.offline || link.awaiting(walletKey);
  const market = useQuery({
    queryKey: key,
    notifyOnChangeProps: syncing ? "all" : undefined,
    structuralSharing: latestMarket,
    queryFn: async ({ signal }) => {
      const { data } = await api.get<Snapshot>(base + "/markets", {
        signal, params: { symbol, timeframe }, timeout: 9000,
      });
      if (symbol && !matchesMarket(data, symbol, timeframe)) throw new Error("Unexpected market snapshot");
      return data;
    },
    // Keep chart tools mounted only across interval changes. A placeholder
    // cannot price an order or survive an instrument or account change.
    placeholderData: (previous, query) => symbol && query?.queryKey[4] === instrument &&
      query.queryKey[5] === bookVersion && previous?.detail?.symbol === symbol &&
      previous.detail.timeframe !== timeframe ? previous : undefined,
    gcTime: symbol ? 0 : 60000,
    refetchInterval: query => streaming || (isAxiosError(query.state.error) && query.state.error.response?.status === 404) ? false : 2000,
  });
  const account = useQuery({
    queryKey: walletKey, enabled: !!token, refetchInterval: streaming ? false : 3000,
    notifyOnChangeProps: walletSyncing ? "all" : undefined,
    structuralSharing: (old, next) => replaceEqualDeep(old, latestAccount(old as Portfolio | undefined, next as Portfolio)),
    queryFn: async ({ signal }) => (await api.get<Portfolio>(base + "/portfolio", { signal, timeout: 9000 })).data,
  });
  const [phase, setPhase] = useState<"idle" | "sending" | "settling">("idle");
  const busy = phase !== "idle";
  // A committed receipt may arrive before its wallet. Release the browser
  // lock immediately, but do not let a stale position seed the next command.
  const [confirmed, setConfirmed] = useState<{ sequence: number; owner: string; order?: Result }>();
  const catchingUp = !!token && confirmed && confirmed.owner === account.data?.user.id &&
    confirmed.sequence > (account.data.sequence ?? 0);
  const [placed, setPlaced] = useState<Result>();
  const [notice, setNotice] = useState<{ text: string; error: boolean; replacement?: string } | null>(null);
  const running = useRef<Receipt>();
  const owner = token ? account.data?.user.id : undefined;
  const pending = useReceipt(owner);
  const stale = syncing || market.isError || market.isPlaceholderData || market.isPaused || !market.data;
  const missingPair = isAxiosError(market.error) && market.error.response?.status === 404;
  const snapshot = useQuoteClock(symbol && !market.isFetchedAfterMount && !market.isPlaceholderData ? undefined : market.data);
  const marketFailed = !missingPair && (syncing || market.isError || market.isPaused);
  const walletFailed = !!token && (walletSyncing || account.isError || account.isPaused);
  const readBlocked = walletFailed || (!!token && !account.data);
  const noLock = !!token && !canCoordinate();
  const unavailable = readBlocked || noLock;
  // The Web Locks callback runs asynchronously. A direction change or wallet
  // reset discards the ticket without changing the market query itself.
  const resetAt = account.data?.reset_at;
  const ticket = useMemo(() => ({ key, pageKey, resetAt }), [key, pageKey, resetAt]);
  const activeTicket = useRef<typeof ticket>();
  useLayoutEffect(() => {
    activeTicket.current = stale || unavailable ? undefined : ticket;
    return () => { activeTicket.current = undefined; };
  }, [ticket, stale, unavailable]);
  const refresh = () => {
    void market.refetch();
    if (token) void client.invalidateQueries({ queryKey: walletKey });
  };

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), notice.error ? 7500 : 3600);
    return () => window.clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    if (!token) client.removeQueries({ queryKey: walletKey });
    setNotice(null);
    setConfirmed(undefined);
    setPlaced(undefined);
    running.current = undefined;
    setPhase("idle");
  }, [token, client, owner]);

  function sameAccount(row: Receipt) {
    return token && token === useAuth.getState().token &&
      row.owner === client.getQueryData<Portfolio>(walletKey)?.user.id;
  }

  function finish(row: Receipt, result: Result | null) {
    if (!sameAccount(row) || !isCurrent(row)) return;
    const sequence = result?.sequence;
    const createsOrder = row.kind === "place" || row.kind === "replace";
    if (sequence) {
      // The wallet may arrive before the Web Locks callback has returned.
      // Keep the lock, but stop announcing an already committed POST as sending.
      if (running.current === row) setPhase("settling");
      setConfirmed(previous => previous?.owner === row.owner && previous.sequence >= sequence
        ? previous : { sequence, owner: row.owner, order: createsOrder ? result : undefined });
    }
    release(row);
    if (createsOrder && result) setPlaced(result);
    if (row.kind === "strategy_portfolio" || row.kind === "copy_control") {
      void client.invalidateQueries({ queryKey: ["exchange", "versions", row.owner] });
    }
    if (!result) {
      setNotice({ text: t("服务已关闭该请求，未入账。", "The server closed this request without posting it."), error: false });
    } else {
      const message = result.replayed ? t("已核实原记录", "Original order confirmed") :
        row.kind === "replace" ? t("练习改单成功", "Paper order replaced") :
        automationEvent(result.event, result.execution?.origin, t) + t("成功", " · Done");
      const rest = result.execution?.remaining;
      const extra = rest && Number(rest) > 0 ? " · " + (result.execution?.resting ? t("剩余挂单 ", "Resting ") :
        result.event === "PARTIAL_CLOSE" ? t("剩余持仓 ", "Still open ") : t("未成交已取消 ", "Unfilled, cancelled ")) + rest : "";
      setNotice({ text: message + extra, error: false, replacement: row.kind === "replace" ? result.id : undefined });
    }
    // A slow account refresh must not keep the command lock after releasing its selector.
    void client.invalidateQueries({ queryKey: walletKey });
  }

  const run: ExchangeData["run"] = async (action: Action) => {
    const needsQuote = action.action === "place" || "quoted_at" in action;
    if (!owner || running.current || pending || catchingUp || unavailable || (stale && needsQuote)) return "rejected";
    const row = { owner, request_id: crypto.randomUUID(), kind: action.action };
    running.current = row;
    setPhase("sending");
    setNotice(null);
    let unresolved = false;
    try {
      const confirmed = await exclusive(owner, async () => {
        if (action.action === "place" || action.action === "replace") {
          const wallet = client.getQueryData<Portfolio>(walletKey);
          if (activeTicket.current !== ticket || !wallet || wallet.reset_at !== resetAt) return false;
          if (action.action === "place") {
            if (!acceptsTicket(instrument, action.order.product, action.order.symbol)) return false;
          } else if (!wallet.active.some(order => order.id === action.id && order.status === "PENDING" &&
              order.limit_price === action.expected_limit_price && order.quantity === action.expected_quantity)) return false;
        }
        if (running.current !== row || !sameAccount(row) || !current() || !reserve(row)) return false;
        try {
          unresolved = true;
          const result = await send(row.request_id, action);
          if (!sameAccount(row)) return false;
          // A proxy can return 200 with an empty or truncated response.
          if (!validResult(result)) return false;
          finish(row, result);
          return true;
        } catch (err) {
          const status = isAxiosError(err) ? err.response?.status : undefined;
          if (sameAccount(row)) {
            // Never clear an ambiguous timeout, even if the proxy used 408.
            if (status && status >= 400 && status < 500 && status !== 408 && isCurrent(row)) {
              release(row);
              unresolved = false;
              setNotice({ text: localError(err, t), error: true });
            }
            refresh();
          }
          return false;
        }
      });
      return confirmed ? "confirmed" : unresolved ? "pending" : "rejected";
    } catch {
      if (unresolved) return "pending";
      if (sameAccount(row)) setNotice({ text: t("无法记录请求编号，操作未发送。请检查浏览器存储权限。",
        "Could not save the request ID. Nothing sent. Check browser storage permissions."), error: true });
      return "rejected";
    } finally {
      if (running.current === row) {
        running.current = undefined;
        setPhase("idle");
      }
    }
  };

  return <Context.Provider value={{
    awaiting: link.awaiting, hidden, bookVersion,
    resetBook: () => setBookVersion(v => v + 1),
    snapshot,
    timeframe, portfolio: token ? account.data : undefined, signedIn: !!token,
    busy: busy || !!pending || !!catchingUp, checking: !!pending && !busy, placed,
    syncingAccount: catchingUp || phase === "settling" ? confirmed : undefined, offline: link.offline,
    actionError: notice?.error ? notice.text : undefined,
    streaming, stale, marketFailed, missingPair, walletFailed, unavailable, run, refresh,
  }}>
    {noLock && !pending && <div className="ex-alert command-recovery" role="alert">
      {t("浏览器无法协调多个窗口，已暂停练习操作。请更新浏览器或系统 WebView，仍可查询原请求。",
        "Paper commands paused. Update the browser or WebView to support cross-tab locks. Receipt lookup is still available.")}
    </div>}
    {pending && !busy && <PendingResult key={pending.request_id + ":" + link.generation} receipt={pending}
      unavailable={readBlocked} current={current} generation={link.generation} finish={result => finish(pending, result)} />}
    {children}
    {notice && !pending && <div className={"notice " + (notice.error ? "negative" : "")} role={notice.error ? "alert" : "status"}>
      {notice.text}
      {notice.replacement && <Link className="gold" to={"/orders?order_id=" + encodeURIComponent(notice.replacement)}
        onClick={() => setNotice(null)}>{t("查看新单", "View new order")}</Link>}
      <button onClick={() => setNotice(null)} aria-label={t("关闭", "Close")}><IconX size={17} /></button>
    </div>}
  </Context.Provider>;
}
