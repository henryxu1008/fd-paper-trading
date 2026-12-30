import { api } from "../api/client";

// Both workspaces must positively identify a local deployment before offering
// local-only features. An unavailable or malformed response is never "off".
export async function readTrialMode(signal?: AbortSignal) {
  const { data } = await api.get<{ enabled: boolean; public_signup?: boolean }>("/auth/trial", { signal, timeout: 8000 });
  if (typeof data?.enabled !== "boolean") throw new Error("Missing trial mode");
  // Older trial servers are invitation-only. Public signup never unlocks local features.
  return { trial: data.enabled, publicSignup: data.enabled && data.public_signup === true };
}
