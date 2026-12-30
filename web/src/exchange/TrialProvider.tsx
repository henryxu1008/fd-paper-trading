import { createContext, useContext, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate } from "react-router-dom";
import { Loading } from "./ui";
import { readTrialMode } from "./trialMode";
import { useT } from "./language";
import { trialText } from "./locales/trial";

type Mode = { trial: boolean | undefined; publicSignup: boolean; retry?: () => void };
const ModeContext = createContext<Mode>({ trial: false, publicSignup: false });
export const useTrial = () => useContext(ModeContext).trial;
export const usePublicSignup = () => useContext(ModeContext).publicSignup;

// As with local-only navigation, never suggest a local installation before
// the server has identified itself. The quote source does not decide this.
export function useSiteText() {
  const t = useT();
  return useTrial() === false ? undefined : trialText(t);
}

export function TrialProvider({ children }: { children: ReactNode }) {
  const mode = useQuery({
    queryKey: ["exchange", "trial-mode"], queryFn: ({ signal }) => readTrialMode(signal),
    retry: false, staleTime: Infinity, networkMode: "always",
  });
  return <ModeContext.Provider value={{
    trial: mode.data?.trial, publicSignup: mode.data?.publicSignup ?? false,
    retry: mode.isError ? mode.refetch : undefined,
  }}>
    {children}
  </ModeContext.Provider>;
}

// Keep the rest of the simulator usable while the deployment mode is loading.
export function ModeRoute({ children, localOnly = false }: { children: ReactNode; localOnly?: boolean }) {
  const { trial, retry } = useContext(ModeContext);
  if (trial === undefined) return <Loading retry={retry} />;
  if (localOnly && trial) return <Navigate to="/" replace />;
  return children;
}
