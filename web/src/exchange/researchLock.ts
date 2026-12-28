import { hashKey } from "@tanstack/react-query";
import { readPlan, toDraft, type Settings } from "./researchModel";
import type { Catalog } from "./useStrategyCatalog";
import type { Translate } from "./language";

export type Study = Settings & { request_id: string };
export interface FrozenRun {
  settings: Settings;
  request_id: string;
  experiment_lock: string;
  submitted: boolean;
}

function key(owner: string) {
  return "fd-exchange-research-v1:" + owner;
}

// Only explicitly locked experiments survive a reload, in this tab and
// under this owner. No credentials, price data or research output.
export function remember(owner: string, run: FrozenRun | null) {
  try {
    if (run) sessionStorage.setItem(key(owner), JSON.stringify(run));
    else sessionStorage.removeItem(key(owner));
    return true;
  } catch { return false; }
}

export function recover(owner: string, catalog: Catalog, yesterday: string, t: Translate): FrozenRun | null {
  try {
    const raw = sessionStorage.getItem(key(owner));
    if (!raw || raw.length > 32768) return null;
    const { settings, request_id, experiment_lock, submitted } = JSON.parse(raw) as FrozenRun;
    if (typeof request_id !== "string" || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(request_id)
        || typeof experiment_lock !== "string" || !/^[0-9a-f]{64}$/.test(experiment_lock)
        || typeof submitted !== "boolean" || !settings.symbols?.length || settings.symbols.length > 4
        || !settings.symbols.every(s => catalog.symbols.includes(s))) return null;
    const plan = readPlan(toDraft(settings), catalog.templates, yesterday, t);
    if (plan.error || hashKey([settings]) !== hashKey([plan.settings])) return null;
    return { settings: plan.settings, request_id, experiment_lock, submitted };
  } catch { return null; }
}
