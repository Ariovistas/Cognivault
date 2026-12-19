// Small fetch wrapper: same-origin cookies, CSRF header on writes, typed errors.
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public requestId = "") {
    super(message);
  }
}

let csrf = "";
export const setCsrf = (token: string) => (csrf = token);

export async function api<T = unknown>(path: string, opts: { method?: string; body?: unknown; form?: FormData; headers?: Record<string, string> } = {}): Promise<T> {
  const method = opts.method ?? (opts.body !== undefined || opts.form ? "POST" : "GET");
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  if (method !== "GET") headers["X-CSRF-Token"] = csrf;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(`/api/v1${path}`, { method, headers, body, credentials: "same-origin" });
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("content-type") ?? "";
  const data = type.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const e = typeof data === "object" && data ? (data as Record<string, string>) : {};
    throw new ApiError(res.status, e.code ?? "error", e.message ?? String(data), e.request_id ?? "");
  }
  return data as T;
}

// ------------------------------------------------------------------ types
export type Role = "owner" | "editor" | "viewer";
export interface User { id: number; username: string; display_name: string; is_admin: boolean; disabled?: boolean }
export interface Workspace { id: number; name: string; role: Role }
export interface Session { user: User; csrf_token: string; workspaces: Workspace[]; version: string }
export interface Doc {
  id: number; name: string; status: "active" | "processing" | "failed"; created_at: string; revision_id: number | null;
  revisions: number; mime: string; bytes: number; pages: number; chunks: number; error: string | null; shared: boolean;
  warnings: string[]; last_job_id: number | null;
}
export interface Job {
  id: number; kind: string; document_id: number | null; document: string | null; state: string; stage: string;
  progress: number; attempts: number; max_attempts: number; error: string | null; created_at: string; finished_at: string | null;
  result: Record<string, unknown> | null;
}
export interface Hit {
  chunk_id: string; document_id: number; document: string; revision_id: number; mime: string; page: number; page_label: string;
  start: number; end: number; heading: string; text: string; score: number; lanes?: Record<string, number>;
  rerank?: { score: number; coverage?: number };
}
export interface SearchResult { query: string; mode: string; results: Hit[]; timings: Record<string, number>; degraded: string | null; searched_documents: number }
export interface Evidence {
  id: string; document_id: number; document: string; revision_id: number; page: number; page_label: string; start: number;
  end: number; heading: string; mime: string; score: number; text: string; cited?: boolean;
}
export interface Claim { text: string; citations: string[]; support?: number }
export interface Answer {
  question: string; status: "answered" | "abstained" | "conflict"; answer: string; claims: Claim[]; evidence: Evidence[];
  generator: string; reason: string | null; warnings?: string[]; turn_id?: number;
  trace: { coverage: number; missing_terms: string[]; mode: string; retrieval_query: string; timings?: Record<string, number> };
}
export interface Page { document_id: number; document: string; mime: string; revision_id: number; ordinal: number; label: string; text: string; text_sha256: string; method: string; confidence: number | null; page_count: number; has_image: boolean; superseded: boolean }
export interface StudyItem {
  id: number; set_id: number; kind: "card" | "quiz"; status: "draft" | "accepted" | "rejected"; edited: boolean;
  content: { front?: string; back?: string; question?: string; choices?: string[]; answer?: number; explanation?: string };
  source: { document_id: number; revision_id: number; page: number; start: number; end: number; excerpt: string };
  interval_days: number; due_on: string | null;
}
export interface StudySet { id: number; name: string; created_at: string; items: number; accepted: number }
export interface GraphNode { id: number; label: string; kind: string; mentions: number }
export interface GraphEdge { id: number; src: number; dst: number; relation: string; method: string; status: string; weight: number; note: string }
export interface Metrics { cases: number; "recall@10": number; "mrr@10": number; "ndcg@10": number; hit_rate_ci95: [number, number]; p50_ms: number; p95_ms: number }
export interface EvalRun {
  id: number; split: string; created_at: string; corpus_fingerprint: string; duration_ms: number; cases?: number;
  retrieval: Record<string, Metrics>; answers: Record<string, { cases: number; correct: number; rate: number; ci95: [number, number] }>;
}

export const fmtBytes = (n: number) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
export const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");
