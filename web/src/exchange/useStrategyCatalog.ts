import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Definition } from "./strategyInputs";

export type Catalog = {
  templates: Definition[]; symbols: string[]; interval: number; days: number; fee: string; scan_limit: number;
};

export function useStrategyCatalog(owner: string, enabled = true) {
  return useQuery({
    queryKey: ["exchange", "portfolio", "strategies", owner],
    queryFn: async ({ signal }) => (await api.get<Catalog>("/exchange/strategies", { signal, timeout: 10000 })).data,
    enabled, staleTime: Infinity,
  });
}
