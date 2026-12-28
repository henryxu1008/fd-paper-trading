import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

export type Role = "member" | "operator" | "analyst" | "auditor" | "moderator" | "support" | "admin";
type Permission = "users" | "roles" | "runtime" | "incident_manage" | "metrics_export" | "audit" | "audit_export" | "support" |
  "moderation" | "operations" | "analytics" | "analytics_export";

export type Publication = {
  id: number; kind: "announcement" | "activity"; title: string; body: string;
  start: number; end: number; published: boolean; revision: number; joined: boolean; participants: number;
};
export type Portal = {
  role: Role; permissions: Permission[]; now: number;
  settings: { enrollment_open: boolean; claims_open: boolean; revision: number };
  announcements: Publication[]; activities: Publication[];
  announcements_before: number | null; activities_before: number | null;
};

export const portalKey = (uid?: string) => ["exchange", "portfolio", "portal", uid];
export function usePortal(uid?: string) {
  const query = useQuery({
    queryKey: portalKey(uid), enabled: !!uid, retry: false, gcTime: 0, staleTime: 5000, refetchInterval: 30000,
    queryFn: async ({ signal }) => (await api.get<Portal>("/exchange/community/portal", { signal, timeout: 10000 })).data,
  });
  // Never authorize a stale tab after a failed refresh. The API checks every request.
  const data = query.isError ? undefined : query.data;
  return { data, permissions: data?.permissions ?? [], retry: query.isError ? () => void query.refetch() : undefined };
}
