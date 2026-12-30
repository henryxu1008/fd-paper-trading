// Keep the wire format for existing browser profiles, including the original
// pending-command key (no separator). Shared language and guest settings stay.
export const pendingKey = (owner: string) => "fd-exchange-pending-v2:" + owner;
export const legacyPendingKey = (owner: string) => "fd-exchange-pending-v1" + owner;
export const workspaceKey = (owner: string) => "fd-paper-terminal-v2:" + owner;
export const researchKey = (owner: string) => "fd-exchange-research-v1:" + owner;
export const devicePrefix = (owner: string) => "fd-practice:" + owner + ":";
export const drawingPrefix = (owner: string) => "fd-paper-lines-v1:" + owner + ":";
export const firstTradePrefix = (owner: string) => "fd-first-trade:" + owner + ":";

function removeKeys(storage: Storage, exact: string[], prefixes: string[]) {
  for (const key of exact) storage.removeItem(key);
  for (let index = storage.length - 1; index >= 0; --index) {
    const key = storage.key(index);
    if (key && prefixes.some(prefix => key.startsWith(prefix))) storage.removeItem(key);
  }
}

export function forgetClosedAccount(owner: string) {
  if (!owner) return;
  // Private browsing can deny either store. Never let that prevent sign-out.
  try {
    removeKeys(localStorage, [pendingKey(owner), workspaceKey(owner)], [devicePrefix(owner), drawingPrefix(owner)]);
  } catch { /* Storage denied. */ }
  try {
    removeKeys(sessionStorage, [legacyPendingKey(owner), researchKey(owner)], [firstTradePrefix(owner)]);
  } catch { /* Storage denied. */ }
}
