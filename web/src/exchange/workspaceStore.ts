import { useEffect, useMemo } from "react";
import { createStore, useStore } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { intervals, type Interval, type Product } from "./types";
import { products } from "./routes";
import { workspaceKey } from "./ownerStorage";

export const initial = { count: 1, rail: true, tape: true, left: 0, right: 0, peers: [] as string[] };
export type Layout = typeof initial;
export type Workspace = { name: string; symbol: string; product: Product; timeframe: Interval; layout: Layout };
export const maxWorkspaces = 8;

const isSymbol = (v: unknown): v is string => typeof v === "string" && /^[A-Z]{5,12}$/.test(v);
const isProduct = (v: unknown): v is Product => typeof v === "string" && Object.keys(products).includes(v);
export const validName = (v: unknown): v is string =>
  typeof v === "string" && !!v.trim() && v === v.trim() && v.length <= 24 && !/\p{Cc}/u.test(v);
const width = (v: unknown, min: number, max: number): v is number =>
  v === 0 || (typeof v === "number" && v >= min && v <= max);

function layout(value: unknown): Layout | undefined {
  if (!value || typeof value !== "object") return;
  const { count, rail, tape, left, right, peers } = value as Partial<Layout>;
  if (count !== 1 && count !== 2 && count !== 4 || typeof rail !== "boolean" || typeof tape !== "boolean"
    || !width(left, 252, 390) || !width(right, 288, 434) || !Array.isArray(peers)
    || peers.length > 3 || !peers.every(isSymbol) || new Set(peers).size !== peers.length) return;
  // Reconstruct only display preferences. A saved object is never a ticket.
  return { count, rail, tape, left, right, peers: [...peers] };
}

function presets(value: unknown): Workspace[] {
  const result: Workspace[] = [];
  if (!Array.isArray(value)) return result;
  for (const item of value.slice(0, maxWorkspaces)) {
    if (!item || typeof item !== "object") continue;
    const { name, symbol, product, timeframe } = item;
    const display = layout(item.layout);
    if (display && validName(name) && isSymbol(symbol) && isProduct(product)
      && intervals.includes(timeframe) && !result.some(row => row.name === name)) {
      result.push({ name, symbol, product, timeframe, layout: display });
    }
  }
  return result;
}

interface Preferences {
  current: Layout;
  saved: Workspace[];
}
interface Store extends Preferences {
  patch: (changes: Partial<Layout>) => void;
  replace: (saved: Workspace[]) => void;
  failed: () => boolean;
}

export function workspaceStore(owner?: string) {
  let failed = false;
  let opening = true;
  // Only guests may hydrate the original unscoped display settings.
  const name = owner ? workspaceKey(owner) : "fd-paper-terminal-v1";
  const store = createStore<Store>()(persist((set, get) => ({
    current: initial, saved: [],
    patch(changes) {
      const current = layout({ ...get().current, ...changes });
      if (current) set({ current });
    },
    replace(saved) { if (owner) set({ saved: presets(saved) }); },
    failed: () => failed,
  }), {
    name,
    storage: createJSONStorage<Preferences>(() => ({
      getItem: key => localStorage.getItem(key),
      setItem: (key, value) => {
        try { localStorage.setItem(key, value); failed = false; }
        catch { failed = true; }
      },
      removeItem: key => localStorage.removeItem(key),
    })),
    partialize: ({ current, saved }) => ({ current, saved }),
    merge: (raw, defaults) => {
      const data = raw as Partial<Preferences> | undefined;
      const display = layout(data?.current ?? (!owner ? raw : undefined));
      return { ...defaults, current: opening ? display ?? initial : defaults.current, saved: owner ? presets(data?.saved) : [] };
    },
  }));
  opening = false;
  return store;
}

export function usePreferences(owner?: string) {
  const store = useMemo(() => workspaceStore(owner), [owner]);
  useEffect(() => {
    if (!owner) return;
    // Keep saved names in sync between tabs. Never apply another tab's
    // active layout, navigate, or restore a draft on a storage event.
    const sync = (event: StorageEvent) => {
      if (event.key === null || event.key === store.persist.getOptions().name) void store.persist.rehydrate();
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [owner, store]);
  return useStore(store);
}
