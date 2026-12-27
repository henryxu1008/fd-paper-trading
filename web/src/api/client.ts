import axios from "axios";
import { useAuth } from "../store/auth";
import { PAPER_EXCHANGE } from "../lib/localPaper";

export const api = axios.create({ baseURL: "/api/v1" });

// Capture the submitting session in the same turn as the guarded request.
api.interceptors.request.use((config) => {
  const token = useAuth.getState().token;
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
}, undefined, { synchronous: true });

// Local logout stays available offline. Capture the original bearer explicitly so a
// slow revocation cannot invalidate a subsequent sign-in on the same tab.
export function signOut() {
  const { token, logout } = useAuth.getState();
  if (PAPER_EXCHANGE && token) {
    void fetch("/api/v1/exchange/security/logout", {
      method: "POST", headers: { Authorization: `Bearer ${token}` }, keepalive: true,
    }).catch(() => undefined);
  }
  logout();
}

// A delayed 401 from an older account must not clear the new owner's session.
api.interceptors.response.use(
  (r) => r,
  (error) => {
    const token = useAuth.getState().token;
    if (error?.response?.status === 401 && error?.config?.url !== "/auth/login" &&
        token && error.config?.headers?.Authorization === `Bearer ${token}`) {
      useAuth.getState().logout();
      if (typeof location !== "undefined") {
        const login = PAPER_EXCHANGE && /^\/classic(?:\/|$)/.test(location.pathname) ? "/classic/login" : "/login";
        if (location.pathname !== login) location.assign(login);
      }
    }
    return Promise.reject(error);
  }
);

/** Extract a human-readable message from an API error response. */
export function apiErrorMessage(error: unknown): string {
  const body = (error as { response?: { data?: { error?: { message?: string } } } })
    ?.response?.data?.error;
  if (body?.message) return body.message;
  return (error as { message?: string })?.message ?? "Request failed";
}
