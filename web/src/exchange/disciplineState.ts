import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

export type Block = "discipline_cooldown" | "discipline_orders" | "discipline_loss" | "discipline_evidence_gap";
export interface Limits {
  max_orders: number | null;
  max_loss: string | null;
}
export interface DisciplineState extends Limits {
  version: number;
  now: number;
  day_start: number;
  day_end: number;
  cooldown_until: number | null;
  orders: number;
  realized_pnl: string | null;
  blocked: Block[];
}

export const periods = [15, 60, 240, 1440] as const;
export type Period = typeof periods[number];
export const endpoint = "/exchange/discipline";

export function parseLimits(count: string, loss: string): Limits | undefined {
  count = count.trim();
  loss = loss.trim();
  if (count && (!/^[1-9]\d{0,3}$/.test(count) || Number(count) > 1000)) return;
  if (loss && (!/^(0|[1-9]\d{0,9})(\.\d{1,2})?$/.test(loss) || Number(loss) < 0.01 || Number(loss) > 1e9)) return;
  return { max_orders: count ? Number(count) : null, max_loss: loss || null };
}

export const disciplineKey = (owner?: string) => ["exchange", "portfolio", "discipline", owner] as const;

export function useDiscipline(owner?: string) {
  return useQuery({
    queryKey: disciplineKey(owner), enabled: !!owner, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => (await api.get<DisciplineState>(endpoint, { signal, timeout: 10000 })).data,
    // Successful commands already invalidate wallet queries. Refresh at UTC
    // rollover or cooldown expiry, and poll more slowly without active rules.
    refetchInterval: query => {
      const d = query.state.data;
      if (!d || query.state.error) return 30000;
      const next = Math.min(d.cooldown_until ?? Infinity, d.day_end);
      return Math.max(1000, Math.min((next - d.now) * 1000, d.max_orders || d.max_loss || d.cooldown_until ? 15000 : 60000));
    },
  });
}
