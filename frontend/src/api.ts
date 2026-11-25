// Typed access to the local backend. Every failure becomes an ApiError with a plain message.

export class ApiError extends Error {
  details: string | null;
  status: number;
  constructor(message: string, details: string | null = null, status = 0) {
    super(message);
    this.details = details;
    this.status = status;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let reply: Response;
  try {
    reply = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (cause) {
    throw new ApiError(
      "reddit-miner is not responding. Check that the program is still running, then try again.",
      cause instanceof Error ? cause.message : null,
    );
  }
  let data: unknown = null;
  try {
    data = await reply.json();
  } catch {
    data = null;
  }
  if (!reply.ok) {
    const info = (data ?? {}) as { message?: string; details?: string | null };
    throw new ApiError(
      info.message ?? "The request could not be completed.",
      info.details ?? `HTTP ${reply.status}`,
      reply.status,
    );
  }
  return data as T;
}

export const get = <T,>(path: string) => request<T>("GET", path);
export const post = <T,>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
export const put = <T,>(path: string, body: unknown) => request<T>("PUT", path, body);
export const del = <T,>(path: string) => request<T>("DELETE", path);

export function toApiError(cause: unknown): ApiError {
  if (cause instanceof ApiError) return cause;
  return new ApiError(
    "Something unexpected happened in the interface.",
    cause instanceof Error ? cause.message : String(cause),
  );
}

// ---- types ----------------------------------------------------------------------------------

export type JobStatus = "queued" | "running" | "paused" | "done" | "failed" | "cancelled" | "awaiting_input";

export interface JobProgress {
  step?: string;
  phase?: string;
  percent?: number;
  pages_fetched?: number;
  posts_stored?: number;
  comments_stored?: number;
  threads_done?: number;
  threads_total?: number;
  eta_sec?: number | null;
  comments_expected?: number;
  media_done?: number | null;
  media_total?: number | null;
  batches_done?: number;
  batches_total?: number;
  labels?: number;
  to_label?: number;
  cached?: number;
  usd?: number;
  budget?: number;
  analysis_id?: number;
}

export interface LogLine {
  id: number;
  ts: number;
  line: string;
}

export interface Job {
  id: number;
  kind: "fetch" | "build" | "export" | "thread_fetch" | "thread_scan" | "thread_analyze";
  subreddit: string;
  params: Record<string, unknown>;
  status: JobStatus;
  control: string | null;
  progress: JobProgress;
  error_message: string | null;
  error_details: string | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  updated_at: number;
  queue?: { position: number; jobs_ahead: number; waiting_for: { id: number; kind: string; subreddit: string } | null } | null;
  log?: LogLine[];
}

export interface Project {
  subreddit: string;
  posts: number;
  comments: number;
  threads: number;
  removed_posts: number;
  first_post_utc: number | null;
  last_post_utc: number | null;
  fetch: { since_utc: number; until_utc: number; phase: string; comments_mode: string } | null;
  last_job: Job | null;
}

export interface Estimate {
  posts: number;
  comments: number;
  requests: number;
  seconds: number;
  over_limit: boolean;
  since_utc: number;
  until_utc: number;
}

export interface CoverageDay {
  date: string;
  posts: number;
  fraction: number;
  low: boolean;
}

export interface Coverage {
  available: boolean;
  posts?: number;
  first_post_utc?: number | null;
  last_post_utc?: number | null;
  median_posts_per_day?: number;
  days?: CoverageDay[];
  low_days?: string[];
  recent_low_days?: string[];
  scores_not_final?: boolean;
}

export interface Stats {
  counts: { posts: number; posts_with_comments_fetched: number; comments: number; threads: number };
  removed_or_deleted_pct: { posts: number; comments: number };
  removed_posts: { count: number; by: Record<string, number> };
  promo_suspect: { threads: number; share_pct: number };
  top_signal_phrases: { category: string; phrase: string; hits: number; threads: number }[];
  top_domains: { domain: string; links: number; threads: number }[];
  top_money_amounts: { amount: string; mentions: number }[];
  top_brand_candidates: { note: string; items: { phrase: string; threads: number }[] };
  question_types: { opener: string; count: number; share_pct: number }[];
}

export interface ThreadRow {
  id: string;
  url: string;
  title: string;
  flair: string | null;
  created_utc: number;
  upvotes: number;
  num_comments: number;
  score: number;
  signals: string[];
  promo_suspect: boolean;
  op_reply_count: number;
  in_pack: boolean;
}

export interface ThreadList {
  total: number;
  items: ThreadRow[];
  flairs: string[];
  pack: string[];
  signal_types: string[];
}

export interface ThreadComment {
  id: string;
  author: string | null;
  depth: number;
  score: number | null;
  text: string;
}

export interface ThreadDetail extends Omit<ThreadRow, "signals"> {
  subreddit: string;
  body: string;
  score_breakdown: Record<string, unknown>;
  matched_signals: Record<string, Record<string, number>>;
  domains: Record<string, number>;
  money_mentions: { text: string; context: string }[];
  brand_candidates: string[];
  comments: ThreadComment[];
  removed_by: string | null;
}

export interface SignalsData {
  lang: string;
  build_language: string;
  languages: string[];
  categories: string[];
  lists: Record<string, string[]>;
  file: string;
}

export interface SignalsTestResult {
  matches: Record<string, Record<string, number>>;
  promo_suspect: boolean;
  total_hits: number;
}

export interface ExportFormat {
  format: string;
  path: string;
  exists: boolean;
  files: number;
  bytes: number;
  modified: number | null;
}

export interface ExportsInfo {
  dir: string;
  exists: boolean;
  formats: ExportFormat[];
  chunks: { name: string; tokens: number }[];
  prompts: { id: number; title: string; prompt: string }[];
  pack_size: number;
  threads: number;
  chunk_token_limit: number;
  comments: number;
  compact_default: number;
  compact_size: number;
}

export interface ExportPreview {
  compact: number;
  threads: number;
  top: number;
  chunks: number;
  chunk_tokens: number;
  jsonl_tokens: number;
  comments_shown: number;
  comments_total: number;
  chunk_token_limit: number;
}

export interface SettingsData {
  rate_limit_per_sec: number;
  language: string;
  languages: string[];
  data_folder: string;
  next_data_folder: string;
  salt: string;
  version: string;
  restart_required?: boolean;
}

// ---- thread mode ----------------------------------------------------------------------------

export interface ThreadMedia {
  position: number;
  kind: "image" | "gallery" | "video_thumbnail" | "preview";
  url: string;
  downloaded_from: string | null;
  local_path: string | null;
  width: number | null;
  height: number | null;
  caption: string | null;
  mime: string | null;
  bytes: number | null;
  status: "ok" | "gone" | "too_large" | "not_image" | "failed" | "skipped";
  status_text: string;
  error: string | null;
  src: string | null;
}

export interface ThreadPostInfo {
  post: {
    id: string;
    subreddit: string;
    title: string;
    body: string;
    flair: string | null;
    score: number;
    num_comments: number;
    created_utc: number;
    url: string;
    link: string | null;
    author: string | null;
  };
  stats: {
    comments_in_archive: number;
    comments_stored: number;
    comments_kept: number;
    placeholders: number;
    removed_or_deleted: number;
    max_depth: number;
    top_level: number;
    op_replies: number;
    coverage_pct: number | null;
    max_comments: number | null;
    capped: boolean;
    complete: boolean;
    fetched_at: number | null;
    archive_retrieved_utc: number | null;
    young: boolean;
  };
  media: ThreadMedia[];
}

export interface ThreadState {
  post_id: string;
  info: ThreadPostInfo | null;
  thread_md: string | null;
  fetch_job: Job | null;
  jobs: Job[];
  analyses: Analysis[];
}

export interface TreeComment {
  id: string;
  author: string | null;
  depth: number;
  score: number | null;
  text: string;
  placeholder: boolean;
  is_op: boolean;
  reply_count: number;
  parent: string | null;
}

export interface ThreadFetchStarted {
  job: Job;
  post_id: string;
  subreddit: string;
  title: string;
}

// ---- AI provider (thread mode) --------------------------------------------------------------

export type AISlot = "scan" | "label" | "synthesize" | "vision";
export type JsonMode = "auto" | "json_schema" | "json_object" | "prompt";

export interface AIModelEntry {
  context_length?: number;
  input_per_m?: number;
  output_per_m?: number;
  json_mode?: JsonMode;
  vision?: boolean;
}

export interface AIModelInfo {
  id: string;
  name: string;
  context_length: number | null;
  input_per_m: number | null;
  output_per_m: number | null;
  json_schema: boolean | null;
  json_object: boolean | null;
  vision: boolean | null;
  source: string;
  priced: boolean;
}

export interface AIProviderView {
  id: string;
  label: string;
  default_base_url: string;
  has_catalog: boolean;
  key_help: string;
  base_url: string;
  slots: Record<AISlot, string | null>;
  models: Record<string, AIModelEntry>;
  key: { set: boolean; hint: string | null; error: string | null };
}

export interface AISettingsView {
  provider: string;
  provider_label: string;
  parallel_batches: number;
  budget_usd: number;
  skip_low_value: boolean;
  providers: AIProviderView[];
  resolved: Record<AISlot, { model: string; info: AIModelInfo; json_mode: JsonMode } | null>;
  slots: AISlot[];
}

export interface AIModelList {
  models: AIModelInfo[];
  fetched_at: number | null;
  stale: boolean;
}

export interface AITestResult {
  provider: string;
  base_url: string;
  model: string;
  slot: string;
  reply: string;
  note: string | null;
  seconds: number;
  usage: { input_tokens: number; output_tokens: number; usd: number | null; estimated: boolean };
}

// ---- thread mode: analyses -----------------------------------------------------------------

export interface AnalysisModels {
  provider: string;
  provider_label: string;
  scan: string | null;
  label: string | null;
  synthesize: string | null;
  vision: string | null;
  info: Record<string, AIModelInfo>;
}

export interface ScanFound {
  present: boolean;
  approx_comments: number;
  approx_count: number | null;
  example_cids: string[];
}

export interface ScanOption {
  id: string;
  title: string;
  why: string;
  evidence_cids: string[];
}

export interface ScanResultView {
  post_summary: string;
  post_main_claim: string;
  entities: { eid: string; name: string; type: string; aliases: string[] }[];
  found: Record<string, ScanFound>;
  options: ScanOption[];
  clarifying_question: string;
  default_option: string;
  comments_sent: number;
  images_described: number;
}

export interface AnalysisCost {
  input_tokens: number;
  output_tokens: number;
  usd: number;
  estimated: boolean;
  calls: number;
  by_step: Record<string, number>;
}

export interface AnalysisCoverage {
  comments_total: number;
  to_label: number;
  labelled: number;
  from_cache: number;
  skipped_low_value: number;
  labels_dropped_bad_id: number;
  quotes_nulled: number;
  retried_missing: number;
  still_missing: number;
  failed_batches: number;
  unlabelled: number;
}

export interface Analysis {
  id: number;
  post_id: string;
  created: number;
  updated: number;
  status: string;
  budget: number;
  goal: { option_id: string | null; text: string | null; user_situation: string | null };
  models: AnalysisModels;
  cost: AnalysisCost;
  scan: ScanResultView | null;
  entities: { eid: string; name: string; type: string; aliases: string[] }[] | null;
  settings: { skip_low_value: boolean; parallel_batches: number; based_on?: number };
  coverage: AnalysisCoverage | null;
  warnings: string[];
  scan_job: Job | null;
  analyze_job: Job | null;
  job: Job | null;
}

export interface StepEstimate {
  input_tokens: number;
  output_tokens: number;
  usd: number | null;
}

export interface ScanEstimate {
  models: AnalysisModels;
  problem: string | null;
  warnings: string[];
  vision: (StepEstimate & { images: number; cached: number }) | null;
  scan: (StepEstimate & { comments_sent: number }) | null;
  usd: number | null;
  budget: number;
}

export interface LabelEstimate extends StepEstimate {
  model: string;
  to_label: number;
  cached: number;
  skipped_low_value: number;
  new: number;
  batches: number;
  spent: number;
  budget: number;
  skip_low_value: boolean;
  synthesize: StepEstimate;
  total_usd: number | null;
}

export interface LabelView {
  cid: string;
  comment_id: string;
  score: number | null;
  author: string | null;
  is_op: boolean;
  relevance: string;
  evidence_type: string;
  claim: string;
  stances: { eid: string; position: string }[];
  outcome: { type: string; eid: string | null; reason: string | null; duration: string | null };
  conditions: { name: string; role: string }[];
  reply_relation: { to: string | null; type: string };
  sentiment: number;
  quote: string | null;
}

// ---- thread mode: the report ---------------------------------------------------------------

export interface ReportItem { cid: string; score: number | null; claim: string; quote: string | null }

export interface Report {
  meta: {
    analysis_id: number;
    post: { title: string; url: string; subreddit: string; post_id: string };
    goal: { option_id: string | null; text: string | null; user_situation: string | null };
    coverage: AnalysisCoverage & { noise: number };
    archive_snapshot_utc: number | null;
    models: { scan: string | null; label: string | null; synthesize: string | null; vision: string | null };
    provider: string;
    cost: AnalysisCost;
    images: { in_post: number; described: number; ignored_no_vision_model: number };
    topic_kind: string;
    created_utc: number;
    warnings: string[];
    comments: Record<string, string>;
  };
  entities: { eid: string; name: string; type: string }[];
  answer: {
    summary: string;
    best_fit_for_situation: { eid: string; why: string; support_cids: string[]; against_cids: string[]; confidence: string; confidence_reason: string }[];
    what_would_change_this: string;
    caveats: string[];
  };
  stance_by_entity: { eid: string; name: string; for: number; against: number; mixed: number; neutral: number; total: number; personal_experience: number; top_for: ReportItem[]; top_against: ReportItem[] }[];
  outcomes_by_entity: { eid: string; name: string; benefited: number; no_benefit: number; mixed: number; adverse: number; total: number; reasons: { label: string; outcome: string; count: number; cids: string[] }[] }[];
  condition_matrix: { condition: string; eid: string | null; benefited: number; no_benefit: number; mixed: number; adverse: number; role_counts: Record<string, number>; cids: string[] }[];
  argument_threads: { root_cid: string; topic: string | null; participants: number; replies: number; disputes: number; agrees: number; sides: { position: string; cids: string[]; total_score: number }[]; resolved: string | null }[];
  analytics: {
    sentiment_distribution: Record<string, number>;
    evidence_type_distribution: Record<string, number>;
    mentions: { eid: string; name: string; type: string; comments: number; avg_sentiment: number }[];
    most_upvoted_claims: Record<"for" | "against" | "benefited" | "no_benefit", ReportItem[]>;
    most_contested: { cid: string; claim: string; contested_score: number; disputes: number; agrees: number; replies: number; score: number | null }[];
  };
}

export interface ReportView {
  report: Report;
  markdown: string;
  llm_copy: string;
  export_dir: string;
}
