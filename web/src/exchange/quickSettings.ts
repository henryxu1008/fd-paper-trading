import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useSessionMutation } from "./sessionMutation";
import { useExchange } from "./data";
import { validAmount } from "./estimate";

export interface QuickSettings {
  owner: string;
  revision: number;
  symbols: string[];
  amounts: string[];
}

export const quickKey = (owner: string) => ["exchange", "quick", owner] as const;
const endpoint = "/exchange/mobile/quick";
const timeout = 10000;

export function validBudgets(values: string[]) {
  return values.length > 0 && values.length <= 4 &&
    values.every(v => validAmount(v, 2) && (v.split(".")[1]?.length ?? 0) <= 2 && Number(v) >= 2) &&
    new Set(values.map(Number)).size === values.length;
}

export function checkSettings(owner: string, p: QuickSettings) {
  if (!p || p.owner !== owner || !Number.isSafeInteger(p.revision) || p.revision < 0 ||
      !Array.isArray(p.symbols) || p.symbols.length > 6 || (p.revision > 0 && !p.symbols.length) ||
      new Set(p.symbols).size !== p.symbols.length ||
      !p.symbols.every(s => typeof s === "string" && /^[A-Z]{5,12}$/.test(s)) ||
      !Array.isArray(p.amounts) || !p.amounts.every(v => typeof v === "string") || !validBudgets(p.amounts))
    throw new Error("Invalid quick settings");
  return p;
}

export function latestSettings(old: QuickSettings | undefined, next: QuickSettings) {
  return old?.owner === next.owner && old.revision >= next.revision ? old : next;
}

export function useQuickSettings(owner: string) {
  const cache = useQueryClient();
  const { hidden, offline, awaiting } = useExchange();
  const previous = useRef(awaiting);
  const settings = useQuery({
    queryKey: quickKey(owner),
    queryFn: async ({ signal }) => checkSettings(owner, (await api.get<QuickSettings>(endpoint, { signal, timeout })).data),
    structuralSharing: (old, next) => latestSettings(old as QuickSettings | undefined, next as QuickSettings),
    enabled: !offline && !hidden, refetchInterval: 15000,
  });
  useEffect(() => {
    if (previous.current === awaiting) return;
    previous.current = awaiting;
    if (!offline) void cache.invalidateQueries({ queryKey: quickKey(owner) });
  }, [awaiting, cache, offline, owner]);
  return settings;
}

export function useSaveQuick(owner: string) {
  const cache = useQueryClient();
  return useSessionMutation<QuickSettings, QuickSettings>({
    mutationFn: async draft => {
      const saved = checkSettings(owner, (await api.put<QuickSettings>(endpoint, draft, { timeout })).data);
      if (saved.revision <= draft.revision) throw new Error("Missing revision");
      return saved;
    },
    onSuccess: saved => { cache.setQueryData(quickKey(owner), saved); },
    // Resolve ambiguous results by reading. No write is retried after reconnect.
    onError: () => { void cache.invalidateQueries({ queryKey: quickKey(owner) }); },
  });
}
