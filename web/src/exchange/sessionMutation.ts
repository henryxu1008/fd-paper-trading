import { useMemo } from "react";
import { useMutation, type MutationFunction, type UseMutationOptions } from "@tanstack/react-query";
import { useAuth } from "../store/auth";
import { disconnected } from "./connection";

// Account writes must not join TanStack's resumable offline queue. Run the
// guard even while offline. USB-forwarded WebViews rely on the local HTTP
// result instead of OS connectivity. Never retry under another identity.
export function useSessionMutation<T, V = void>(
  options: UseMutationOptions<T, Error, V> & { mutationFn: MutationFunction<T, V> },
) {
  const token = useAuth(state => state.token);
  // A pending observer inherits new options on render unless its mutation
  // key changes. Detach it on account switches without putting tokens in keys.
  const scope = useMemo(() => crypto.randomUUID(), [token]);
  const current = () => !!token && token === useAuth.getState().token;
  return useMutation<T, Error, V>({
    ...options, networkMode: "always", retry: false, gcTime: 0,
    mutationKey: ["exchange", scope, ...(options.mutationKey ?? [])],
    onSuccess: (...args) => current() ? options.onSuccess?.(...args) : undefined,
    onError: (...args) => current() ? options.onError?.(...args) : undefined,
    onSettled: (...args) => current() ? options.onSettled?.(...args) : undefined,
    mutationFn: async variables => {
      if (!current() || disconnected()) throw new Error("Session unavailable");
      const result = await options.mutationFn(variables);
      if (!current()) throw new Error("Session changed");
      return result;
    },
  });
}
