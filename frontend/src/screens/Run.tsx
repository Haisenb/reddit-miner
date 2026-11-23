// Screen 2: follow a run. Progress, counters, pause/resume/cancel, log, coverage, data summary.

import { useEffect, useMemo, useRef, useState } from "react";
import { Activity, ChevronRight, Pause, Play, Square } from "lucide-react";
import { get, post, toApiError, type ApiError, type Coverage, type Job, type JobStatus, type LogLine, type Stats } from "../api";
import { useApp } from "../App";
import { clock, dayTime, duration, num, removerLabel, signalLabel } from "../lib/format";
import { Badge, Button, Card, ConfirmDialog, cx, EmptyState, ErrorBox, Loading, Notice, Page, Stat, useLoad } from "../ui";

const STATUS: Record<JobStatus, { label: string; tone: "neutral" | "accent" | "warn" | "danger" }> = {
  queued: { label: "Waiting", tone: "neutral" },
  running: { label: "Running", tone: "accent" },
  paused: { label: "Paused", tone: "warn" },
  done: { label: "Finished", tone: "neutral" },
  failed: { label: "Stopped with an error", tone: "danger" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  awaiting_input: { label: "Waiting for your choice", tone: "accent" },
};

const KIND: Record<string, string> = {
  fetch: "Download", build: "Build threads", export: "Export",
  thread_fetch: "Thread download", thread_scan: "Thread scan", thread_analyze: "Thread analysis",
};
const STEP: Record<string, string> = {
  posts: "Downloading posts", comments: "Downloading comments", build: "Building threads",
  export: "Writing export files", done: "Finished",
};

/** "Waiting for Download of r/askreddit to finish (position 2 in the queue)". */
export function waitingText(job: Job): string {
  const ahead = job.queue?.waiting_for;
  if (!ahead) return "Waiting to start";
  const what = ahead.kind.startsWith("thread_") ? `${KIND[ahead.kind]} of a post in r/${ahead.subreddit}`
    : `${KIND[ahead.kind] ?? "job"} of r/${ahead.subreddit}`;
  return `Waiting for ${what} to finish (position ${job.queue?.position ?? 1} in the queue)`;
}

export function StatusBadge({ status }: { status: JobStatus }) {
  return <Badge tone={STATUS[status].tone}>{STATUS[status].label}</Badge>;
}

const isActive = (job: Job | null) => job !== null && (job.status === "queued" || job.status === "running");

/** Follow one job live over server-sent events, with polling as a fallback. */
export function useLiveJob(initial: Job | null, onFinished: () => void) {
  const [job, setJob] = useState<Job | null>(initial);
  const [log, setLog] = useState<LogLine[]>([]);
  const finished = useRef(onFinished);
  finished.current = onFinished;
  const id = initial?.id ?? null;
  const active = isActive(initial);

  useEffect(() => { setJob(initial); }, [initial]);

  useEffect(() => {
    if (id === null) { setLog([]); return; }
    let closed = false;
    let source: EventSource | null = null;
    let timer: number | undefined;
    const seen = new Set<number>();
    setLog([]);

    const apply = (next: Job) => {
      if (closed) return;
      const lines = (next.log ?? []).filter((line) => !seen.has(line.id));
      lines.forEach((line) => seen.add(line.id));
      if (lines.length > 0) setLog((old) => [...old, ...lines].slice(-1500));
      setJob((old) => {
        if (old && old.id === next.id && isActive(old) && !isActive(next)) window.setTimeout(() => finished.current(), 0);
        return next;
      });
    };
    const poll = async () => {
      try {
        const last = Math.max(0, ...seen);
        const next = await get<Job>(`/api/jobs/${id}?after=${last}`);
        apply(next);
        if (!closed && isActive(next)) timer = window.setTimeout(poll, 1500);
      } catch {
        if (!closed) timer = window.setTimeout(poll, 3000);
      }
    };

    if (active && typeof EventSource !== "undefined") {
      source = new EventSource(`/api/jobs/${id}/events`);
      source.addEventListener("job", (event) => apply(JSON.parse((event as MessageEvent).data) as Job));
      source.addEventListener("end", () => { source?.close(); });
      source.onerror = () => { source?.close(); if (!closed) void poll(); };
    } else {
      void poll();
    }
    return () => { closed = true; source?.close(); window.clearTimeout(timer); };
  }, [id, active]);

  return { job, log };
}

export function RunScreen() {
  const app = useApp();
  const sub = app.current;
  const jobs = useLoad(() => sub ? get<{ jobs: Job[] }>(`/api/jobs?subreddit=${sub}`) : Promise.resolve({ jobs: [] }), `jobs-${sub}`);
  const coverage = useLoad(() => sub ? get<Coverage>(`/api/projects/${sub}/coverage`) : Promise.resolve({ available: false } as Coverage), `cov-${sub}`);
  const stats = useLoad(() => sub ? get<Stats>(`/api/projects/${sub}/stats`) : Promise.resolve(null), `stats-${sub}`);

  const list = jobs.data?.jobs ?? [];
  const focus = useMemo(
    () => list.find((j) => isActive(j)) ?? list.find((j) => j.kind === "fetch") ?? list[0] ?? null,
    [list],
  );
  const refresh = () => { jobs.reload(); coverage.reload(); stats.reload(); app.reloadProjects(); };
  const live = useLiveJob(focus, refresh);

  // while a download runs, keep the coverage chart and the summary fresh
  const running = isActive(live.job);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => { coverage.reload(); stats.reload(); }, 10000);
    return () => window.clearInterval(timer);
  }, [running, coverage.reload, stats.reload]);

  if (!sub) {
    return (
      <Page title="Run" subtitle="Follow a download while it runs.">
        <EmptyState icon={<Activity size={28} strokeWidth={1.5} />} title="No project selected" action={<Button variant="primary" onClick={() => app.go("projects")}>Go to Projects</Button>}>
          Start a project first. Its progress will show here.
        </EmptyState>
      </Page>
    );
  }

  return (
    <Page title={`Run: r/${sub}`} subtitle="Runs continue in the background, even if you close or reload this window.">
      {jobs.error ? <ErrorBox error={jobs.error} onRetry={jobs.reload} /> : null}
      {jobs.loading && jobs.data === null ? <Card><Loading label="Loading runs" /></Card> : null}
      {jobs.data !== null && live.job === null ? (
        <EmptyState icon={<Activity size={28} strokeWidth={1.5} />} title="No runs yet for this project" action={<Button variant="primary" onClick={() => app.go("projects")}>Start a run</Button>}>
          This data was added without the interface (for example with the command line). Start a run from Projects to download more.
        </EmptyState>
      ) : null}
      {live.job ? <JobPanel job={live.job} log={live.log} onChanged={refresh} /> : null}

      <CoverageCard coverage={coverage.data} loading={coverage.loading && coverage.data === null} error={coverage.error} onRetry={coverage.reload} />
      <SummaryCard stats={stats.data} loading={stats.loading && stats.data === null} error={stats.error} onRetry={stats.reload} />

      {list.length > 1 ? (
        <Card title="Recent jobs">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[12px] uppercase tracking-wide text-faint">
                <th scope="col" className="pb-2 font-medium">Job</th>
                <th scope="col" className="pb-2 font-medium">Status</th>
                <th scope="col" className="pb-2 font-medium">Started</th>
                <th scope="col" className="pb-2 font-medium">Finished</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {list.slice(0, 8).map((j) => (
                <tr key={j.id}>
                  <td className="py-2 text-ink">{KIND[j.kind] ?? j.kind}</td>
                  <td className="py-2"><StatusBadge status={j.status} /></td>
                  <td className="py-2 text-muted">{dayTime(j.started_at ?? j.created_at)}</td>
                  <td className="py-2 text-muted">{j.finished_at !== null ? dayTime(j.finished_at) : "not yet"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      ) : null}
    </Page>
  );
}

function JobPanel({ job, log, onChanged }: { job: Job; log: LogLine[]; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [logOpen, setLogOpen] = useState(false);
  const logRef = useRef<HTMLDivElement>(null);
  const p = job.progress;
  const percent = Math.max(0, Math.min(100, p.percent ?? (job.status === "done" ? 100 : 0)));
  const stopping = job.status === "running" && job.control !== null;
  const step = job.status === "done" ? "Finished"
    : job.status === "queued" ? waitingText(job)
    : stopping ? (job.control === "cancel" ? "Cancelling after the current page" : "Pausing after the current page")
    : STEP[p.step === "fetch" ? (p.phase ?? "posts") : (p.step ?? "")] ?? "Preparing";

  useEffect(() => {
    if (logOpen && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [log, logOpen]);

  async function act(action: "pause" | "resume" | "cancel") {
    setBusy(action);
    setError(null);
    try {
      await post<Job>(`/api/jobs/${job.id}/${action}`);
      onChanged();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
      setConfirmCancel(false);
    }
  }

  const canPause = job.kind === "fetch" && (job.status === "running" || job.status === "queued") && !stopping;
  const canResume = job.status === "paused" || job.status === "failed";
  const canCancel = job.status === "running" || job.status === "queued" || job.status === "paused" || job.status === "failed";
  const eta = job.status === "running" && typeof p.eta_sec === "number" ? `about ${duration(p.eta_sec)}` : job.status === "done" ? "done" : "not running";

  return (
    <Card
      title={KIND[job.kind] ?? "Job"}
      description={`Started ${dayTime(job.started_at ?? job.created_at)}`}
      actions={<span data-testid="job-status"><StatusBadge status={job.status} /></span>}
    >
      <div className="flex flex-col gap-5">
        <div>
          <div className="mb-2 flex items-baseline justify-between gap-4 text-sm">
            <span className="font-medium text-ink" data-testid="job-step">{step}</span>
            <span className="tabular-nums text-muted">{percent.toFixed(0)}%</span>
          </div>
          <div
            role="progressbar" aria-label="Run progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}
            className="h-2.5 w-full overflow-hidden rounded-full bg-sunken"
          >
            <div
              className={cx("h-full rounded-full transition-[width] duration-500", job.status === "failed" ? "bg-danger" : job.status === "paused" || job.status === "cancelled" ? "bg-line-strong" : "bg-accent")}
              style={{ width: `${percent}%` }}
            />
          </div>
        </div>

        {job.kind === "fetch" ? (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Pages fetched" value={num(p.pages_fetched)} />
            <Stat label="Posts stored" value={num(p.posts_stored)} />
            <Stat label="Comments stored" value={num(p.comments_stored)} note={(p.threads_total ?? 0) > 0 ? `${num(p.threads_done)} of ${num(p.threads_total)} threads` : undefined} />
            <Stat label="Time left" value={eta} />
          </div>
        ) : null}

        {job.status === "paused" ? (
          <Notice title="This run is paused">Nothing is lost. Press Resume to continue from where it stopped.</Notice>
        ) : null}
        {job.status === "failed" ? <ErrorBox message={job.error_message ?? "This run stopped with an error."} details={job.error_details} /> : null}
        {error ? <ErrorBox error={error} /> : null}

        <div className="flex flex-wrap gap-2">
          {canPause ? <Button icon={<Pause size={16} aria-hidden="true" />} busy={busy === "pause"} onClick={() => void act("pause")}>Pause</Button> : null}
          {canResume ? <Button variant="primary" icon={<Play size={16} aria-hidden="true" />} busy={busy === "resume"} onClick={() => void act("resume")}>Resume</Button> : null}
          {canCancel ? <Button variant="danger" icon={<Square size={14} aria-hidden="true" />} disabled={stopping} onClick={() => setConfirmCancel(true)}>Cancel</Button> : null}
        </div>

        <div className="border-t border-line pt-4">
          <button
            type="button"
            className="inline-flex items-center gap-1.5 text-sm font-medium text-muted hover:text-ink"
            aria-expanded={logOpen}
            aria-controls="run-log"
            onClick={() => setLogOpen((v) => !v)}
          >
            <ChevronRight size={15} className={cx("transition-transform", logOpen && "rotate-90")} aria-hidden="true" />
            {logOpen ? "Hide log" : "Show log"} ({num(log.length)} lines)
          </button>
          {logOpen ? (
            <div id="run-log" ref={logRef} tabIndex={0} className="mt-3 max-h-72 overflow-auto rounded-md border border-line bg-sunken px-3 py-2 font-mono text-[12px] leading-5 text-ink">
              {log.length === 0 ? <span className="text-faint">No log lines yet.</span> : log.map((line) => (
                <div key={line.id} className="whitespace-pre-wrap break-words">
                  <span className="text-faint">{clock(line.ts)}</span>{"  "}{line.line}
                </div>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      <ConfirmDialog
        open={confirmCancel} title="Cancel this run?" confirmLabel="Cancel the run" danger busy={busy === "cancel"}
        onConfirm={() => void act("cancel")} onCancel={() => setConfirmCancel(false)}
      >
        The run stops and cannot be resumed from here. Everything downloaded so far stays in the project.
      </ConfirmDialog>
    </Card>
  );
}

function CoverageCard({ coverage, loading, error, onRetry }: { coverage: Coverage | null; loading: boolean; error: ApiError | null; onRetry: () => void }) {
  const days = coverage?.days ?? [];
  const peak = Math.max(1, ...days.map((d) => d.posts));
  const low = coverage?.low_days ?? [];
  const recent = coverage?.recent_low_days ?? [];
  const labelEvery = Math.max(1, Math.ceil(days.length / 10));
  return (
    <Card title="Coverage" description="Posts stored per day (UTC). Days with far fewer posts than usual are marked.">
      {error ? <ErrorBox error={error} onRetry={onRetry} /> : loading ? <Loading label="Loading coverage" lines={2} /> : days.length === 0 ? (
        <EmptyState title="No posts stored yet">The chart fills in as soon as the first page of posts arrives.</EmptyState>
      ) : (
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Posts in range" value={num(coverage?.posts)} />
            <Stat label="Typical day" value={`${num(Math.round(coverage?.median_posts_per_day ?? 0))} posts`} />
            <Stat label="First post" value={dayTime(coverage?.first_post_utc).split(",")[0]} />
            <Stat label="Last post" value={dayTime(coverage?.last_post_utc).split(",")[0]} />
          </div>
          <figure>
            <div className="flex h-40 items-end gap-[3px] border-b border-line-strong" role="img" aria-label={`Posts per day for ${days.length} days. ${low.length} day(s) look incomplete.`}>
              {days.map((d) => (
                <div key={d.date} className="group relative flex h-full min-w-0 flex-1 items-end" title={`${d.date}: ${d.posts} posts${d.low ? " (suspiciously few)" : ""}${d.fraction < 1 ? " (partial day)" : ""}`}>
                  <div
                    data-low={d.low ? "true" : "false"}
                    className={cx("w-full rounded-t-sm", d.low ? "bg-warn" : "bg-accent", d.fraction < 1 && !d.low && "opacity-60")}
                    style={{ height: `${Math.max(d.posts > 0 ? 3 : 1, (100 * d.posts) / peak)}%` }}
                  />
                </div>
              ))}
            </div>
            <div className="mt-1.5 flex gap-[3px] text-[11px] text-faint" aria-hidden="true">
              {days.map((d, i) => (
                <div key={d.date} className="min-w-0 flex-1 overflow-visible whitespace-nowrap">{i % labelEvery === 0 ? d.date.slice(5) : ""}</div>
              ))}
            </div>
            <figcaption className="mt-3 flex flex-wrap gap-4 text-[12px] text-muted">
              <span className="inline-flex items-center gap-1.5"><span className="size-2.5 rounded-sm bg-accent" aria-hidden="true" />Normal day</span>
              <span className="inline-flex items-center gap-1.5"><span className="size-2.5 rounded-sm bg-warn" aria-hidden="true" />Suspiciously few posts</span>
              <span className="inline-flex items-center gap-1.5"><span className="size-2.5 rounded-sm bg-accent opacity-60" aria-hidden="true" />Partial day</span>
            </figcaption>
          </figure>
          {recent.length > 0 ? (
            <Notice tone="warn" title="The most recent days look incomplete">
              {recent.join(", ")}: the archive can lag by 1 to 3 days. Run the same download again later to fill them in.
            </Notice>
          ) : null}
          {low.filter((d) => !recent.includes(d)).length > 0 ? (
            <Notice tone="warn" title="Some days have suspiciously few posts">
              {low.filter((d) => !recent.includes(d)).join(", ")}: the archive may have gaps on these days, so findings for them are less reliable.
            </Notice>
          ) : null}
          {coverage?.scores_not_final ? (
            <Notice>Upvote and comment counts for posts from the last 36 hours are not final yet in the archive.</Notice>
          ) : null}
        </div>
      )}
    </Card>
  );
}

function SummaryCard({ stats, loading, error, onRetry }: { stats: Stats | null; loading: boolean; error: ApiError | null; onRetry: () => void }) {
  const removed = stats?.removed_posts ?? { count: 0, by: {} };
  const breakdown = Object.entries(removed.by);
  const known = breakdown.reduce((sum, [, n]) => sum + n, 0);
  return (
    <Card title="Data summary" description="What is stored for this project, including the share of removed content.">
      {error ? <ErrorBox error={error} onRetry={onRetry} /> : loading || stats === null ? <Loading label="Loading summary" lines={2} /> : stats.counts.posts === 0 ? (
        <EmptyState title="Nothing stored yet">Counts appear here once posts are downloaded.</EmptyState>
      ) : (
        <div className="flex flex-col gap-5">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Posts" value={num(stats.counts.posts)} note={`${num(stats.counts.posts_with_comments_fetched)} with comments fetched`} />
            <Stat label="Comments" value={num(stats.counts.comments)} />
            <Stat label="Threads built" value={num(stats.counts.threads)} note={`${num(stats.promo_suspect.threads)} promo suspect`} />
            <Stat label="Removed share" value={`${stats.removed_or_deleted_pct.posts}%`} note={`of posts; ${stats.removed_or_deleted_pct.comments}% of comments`} />
          </div>
          <div data-testid="removed-share">
            <h3 className="text-[13px] font-semibold text-ink">Removed share</h3>
            <p className="mt-1 text-sm text-muted">
              {num(removed.count)} of {num(stats.counts.posts)} posts ({stats.removed_or_deleted_pct.posts}%) were removed or deleted on Reddit.
              Their text is not stored. A removed post only becomes a thread if comments under it survive.
            </p>
            {breakdown.length > 0 ? (
              <ul className="mt-2 flex flex-col gap-1 text-sm text-ink">
                {breakdown.map(([who, n]) => (
                  <li key={who} className="flex items-center gap-3">
                    <span className="w-14 text-right font-semibold tabular-nums">{num(n)}</span>
                    <span className="h-2 w-40 shrink-0 overflow-hidden rounded-sm bg-sunken" aria-hidden="true">
                      <span className="block h-full rounded-sm bg-line-strong" style={{ width: `${Math.max(3, (100 * n) / Math.max(1, removed.count))}%` }} />
                    </span>
                    <span className="text-muted">removed {removerLabel(who)}</span>
                  </li>
                ))}
                {removed.count > known ? (
                  <li className="flex items-center gap-3">
                    <span className="w-14 text-right font-semibold tabular-nums">{num(removed.count - known)}</span>
                    <span className="w-40 shrink-0" aria-hidden="true" />
                    <span className="text-muted">removed, reason not recorded{known === 0 ? " (downloaded before reasons were stored)" : ""}</span>
                  </li>
                ) : null}
              </ul>
            ) : removed.count > 0 ? (
              <p className="mt-1 text-[13px] text-faint">Who removed them was not recorded for this data. Download it again to see the breakdown.</p>
            ) : null}
          </div>
          {stats.top_signal_phrases.length > 0 ? (
            <div>
              <h3 className="text-[13px] font-semibold text-ink">Most frequent signal phrases</h3>
              <ul className="mt-2 flex flex-wrap gap-2">
                {stats.top_signal_phrases.slice(0, 12).map((s) => (
                  <li key={`${s.category}-${s.phrase}`} className="rounded border border-line bg-sunken px-2 py-1 text-[13px] text-ink">
                    {s.phrase} <span className="text-faint">{signalLabel(s.category)}, {num(s.hits)} hits</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      )}
    </Card>
  );
}
