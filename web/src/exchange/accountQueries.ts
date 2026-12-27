import { queryOptions } from "@tanstack/react-query";
import { api } from "../api/client";
import { endpoint as demoPath, type Snapshot } from "./connectionOrders";
import { endpoint as livePath, type Overview } from "./venueModel";

// Only read locally recorded account state. Remote refresh, account checks and
// execution remain explicit actions on the dedicated account pages.
export const demoOverview = (owner: string) => queryOptions<Snapshot>({
  queryKey: ["exchange", "portfolio", "connections", owner], gcTime: 0, retry: false,
  refetchInterval: result => result.state.data?.connections.some(c => c.stream) ? 3000
    : result.state.data?.connections.some(c => c.credential?.source === "system") ? 5000
    : result.state.data?.okx_rehearsal?.result === "pending" ? 15000 : false,
  queryFn: async ({ signal }) => (await api.get<Snapshot>(demoPath, { signal, timeout: 10000 })).data,
});

export const liveOverview = (owner: string) => queryOptions<Overview>({
  queryKey: ["exchange", "portfolio", "venues", owner], gcTime: 0, retry: false,
  refetchInterval: result => result.state.data?.accounts.some(a => a.stream) ? 3000
    : result.state.data?.managed ? 5000
    : result.state.data?.detached?.length ? 15000
    : result.state.data?.accounts.some(a => a.armed || a.writable || a.keys_checked_at || a.recovery) ? 15000 : false,
  queryFn: async ({ signal }) => (await api.get<Overview>(livePath, { signal, timeout: 15000 })).data,
});
