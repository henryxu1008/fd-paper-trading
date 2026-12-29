import { useRef, useState } from "react";
import { hashKey, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Listing } from "./Community";
import { localError, useT, type Translate } from "./language";

export interface Comment {
  id: number;
  author: string;
  mine: boolean;
  text: string;
  created_at: number;
  reported: boolean;
}
export interface Post extends Comment {
  comments: number;
  saved: boolean;
  trader: Listing | null;
}
export interface Profile {
  author: string;
  mine: boolean;
  posts: number;
  comments: number;
  traders: Listing[];
}
export interface MyReport {
  id: number;
  item_id: number;
  kind: "post" | "comment";
  reason: string;
  created_at: number;
  status: "open" | "hidden" | "dismissed";
  decided_at: number | null;
}
export interface Report extends MyReport {
  author: string;
  text: string;
  decision: string | null;
}
export interface Appeal {
  id: number;
  item_id: number;
  kind: "post" | "comment";
  text: string;
  policy: "spam" | "misleading" | "abuse" | "other";
  hidden_at: number;
  withdrawn: boolean;
  status: "hidden" | "pending" | "upheld" | "restored";
  reason: string | null;
  appealed_at: number | null;
  response: string | null;
  reviewed_at: number | null;
  notes?: string;
  can_review?: boolean;
}

export function policies(t: Translate) {
  return {
    misleading: t("误导性陈述", "Misleading claims"), spam: t("垃圾广告", "Spam"),
    abuse: t("骚扰或辱骂", "Harassment or abuse"), other: t("其他原因", "Other"),
  };
}

type Page<T> = { items: T[]; before: number | null };
type Params = Record<string, number | string | undefined>;

const base = "/exchange/social";
const scope = (owner: string) => ["exchange", "portfolio", "social", owner];

export function useSocialQuery<T>(owner: string, path: string, params: Params = {}) {
  return useQuery({
    queryKey: [...scope(owner), path, params],
    queryFn: async ({ signal }) => (await api.get<T>(base + path, { params, signal, timeout: 10000 })).data,
    refetchInterval: 15000, gcTime: 0, retry: false,
  });
}

// Only the current page is polled. Each feed, thread and moderation view owns
// its cursor history, so navigating back does not refetch the entire history.
export function useSocialPage<T, Extra = unknown>(owner: string, path: string, params: Params = {}) {
  const [history, setHistory] = useState<number[]>([]);
  const query = useSocialQuery<Page<T> & Extra>(owner, path, { ...params, before: history.at(-1) });
  const before = query.data?.before;
  return {
    query, page: history.length + 1,
    previous: history.length ? () => setHistory(h => h.slice(0, -1)) : undefined,
    next: before != null ? () => setHistory(h => [...h, before]) : undefined,
    first: () => setHistory([]),
  };
}

export function socialError(error: unknown, t: Translate): string {
  const response = (error as { response?: { status?: number; data?: { error?: { code: string } } } })?.response;
  switch (response?.data?.error?.code) {
    case "consent_required": return t("请先确认公开范围。", "Confirm who can see your post first.");
    case "invalid_content": return t("请检查内容长度和字符。", "Check the text length and characters.");
    case "own_report": return t("不能举报自己的内容。", "You cannot report your own content.");
    case "already_reported": return t("已收到你的举报。", "We already received your report.");
    case "report_closed": return t("这条举报已处理。", "This report has already been reviewed.");
    case "appeal_closed": return t("申诉状态已更新，请刷新查看。", "The appeal status has changed. Refresh for updates.");
    case "review_conflict": return t("请由另一位审核员处理。", "A different moderator must handle this case.");
    case "not_found": return t("该内容已不可见。", "This content is no longer available.");
    case "idempotency_conflict": return t("请求发生冲突，请刷新后核对。", "Conflicting request. Refresh to check the result.");
    default: return localError(error, t);
  }
}

// Keep retry identity local to the mounted form. Never persist drafts,
// passwords, report details or requests in the browser's storage.
export function useSocialWrite(owner: string) {
  const t = useT();
  const cache = useQueryClient();
  const retry = useRef<{ fingerprint: string; request_id: string }>();
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  async function write(path: string, changes: Record<string, unknown>, password?: string) {
    if (submitting.current) return false;
    submitting.current = true;
    setBusy(true);
    setError(undefined);
    try {
      const fingerprint = hashKey([owner, path, changes]);
      if (retry.current?.fingerprint !== fingerprint) {
        retry.current = { fingerprint, request_id: crypto.randomUUID() };
      }
      await api.post(base + path, { ...changes, ...(password ? { password } : {}), request_id: retry.current.request_id },
        { timeout: 15000 });
      retry.current = undefined;
      await Promise.all([scope(owner), ["exchange", "portfolio", "traders", owner]]
        .map(queryKey => cache.invalidateQueries({ queryKey })));
      return true;
    } catch (err) {
      // Axios errors retain the submitted body, including admin credentials.
      setError(socialError(err, t));
      return false;
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }
  return { write, busy, error };
}
