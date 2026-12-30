import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";

interface AuthState {
  token: string | null;
  closed: boolean;
  setToken: (token: string | null) => void;
  logout: (reason?: "closed") => void;
}

// JWT kept in sessionStorage (cleared when the tab closes). Short-lived access
// tokens; refresh-token rotation is deferred (re-login on expiry).
export const useAuth = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      closed: false,
      setToken: (token) => set({ token, closed: false }),
      logout: (reason) => set({ token: null, closed: reason === "closed" }),
    }),
    {
      name: "fd-paper-trading-auth",
      // Account closure is a transient sign-out notice, never a saved identity.
      partialize: ({ token }) => ({ token }),
      storage: createJSONStorage(() => sessionStorage),
    }
  )
);
