// Thread mode: AI analysis of one Reddit post. Step 1 downloads the post and its comments,
// steps 2 and 3 (ThreadAnalysis.tsx) scan the thread and label its comments.

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { BookOpen, ExternalLink, MessageSquareText, Pause, Play, Square, X } from "lucide-react";
import {
  get, post, toApiError, type ApiError, type Job, type ThreadFetchStarted, type ThreadPostInfo,
  type ThreadState, type TreeComment,
} from "../api";
import { day, dayTime, num } from "../lib/format";
import {
  Badge, Button, Card, ConfirmDialog, cx, EmptyState, ErrorBox, Field, inputClass, Loading, Notice,
  Page, Stat, useLoad,
} from "../ui";
import { StatusBadge, useLiveJob, waitingText } from "./Run";
import { MediaGallery } from "./ThreadMedia";
import { ThreadAnalysis } from "./ThreadAnalysis";

/** The post shown on this screen lives in the address: #/thread?post=<id>. */
function readPostParam(): string | null {
  const query = window.location.hash.split("?")[1] ?? "";
  const id = new URLSearchParams(query).get("post");
  return id && /^[a-z0-9]{2,16}$/.test(id) ? id : null;
}

export function ThreadScreen() {
  const [postId, setPostId] = useState<string | null>(readPostParam);
  const [url, setUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<ApiError | null>(null);
  const [reading, setReading] = useState(false);
  const [focus, setFocus] = useState<string | null>(null);

  useEffect(() => {
    const onHash = () => setPostId(readPostParam());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => { setReading(false); setFocus(null); }, [postId]);

  const state = useLoad(
    () => (postId ? get<ThreadState>(`/api/thread/${postId}`) : Promise.resolve(null)),
    `thread-${postId}`,
  );
  const reload = state.reload;
  const live = useLiveJob(state.data?.fetch_job ?? null, reload);
  const info = state.data?.info ?? null;
  const job = live.job;
  // opened from the Threads screen: show the post's address so "Fetch" can refresh it
  const loadedUrl = info?.post.url ?? "";
  useEffect(() => { if (loadedUrl) setUrl((old) => old || loadedUrl); }, [loadedUrl]);
  const downloading = job !== null && (job.status === "queued" || job.status === "running");

  async function start(event: FormEvent) {
    event.preventDefault();
    setStarting(true);
    setStartError(null);
    try {
      const started = await post<ThreadFetchStarted>("/api/thread/fetch", { url });
      window.location.hash = `/thread?post=${started.post_id}`;
      setPostId(started.post_id);
      reload();
    } catch (cause) {
      setStartError(toApiError(cause));
    } finally {
      setStarting(false);
    }
  }

  return (
    <Page title="Thread" subtitle="Analyse one Reddit post and its comments with AI: download it, scan it, then label every comment.">
      <div className="flex min-h-0 items-start gap-6">
        <div className="flex min-w-0 flex-1 flex-col gap-6">
          <Card title="1. Fetch the post" description="Paste the address of one Reddit post.">
            <form className="flex flex-col gap-4" onSubmit={(e) => void start(e)}>
              <div className="flex flex-wrap items-end gap-3">
                <Field label="Reddit post address" className="min-w-[260px] flex-1">
                  {(props) => (
                    <input
                      {...props} type="text" inputMode="url" autoComplete="off" spellCheck={false}
                      className={inputClass} value={url} onChange={(e) => setUrl(e.target.value)}
                      placeholder="https://www.reddit.com/r/NooTopics/comments/1xyclzk/..."
                    />
                  )}
                </Field>
                <Button type="submit" variant="primary" busy={starting} disabled={url.trim() === "" || downloading}>Fetch</Button>
              </div>
              <Notice>
                The post comes from the Arctic Shift archive, not from live Reddit. Posts younger than about 3 days may be
                incomplete, and upvote counts are snapshots from when the archive saved them.
              </Notice>
              {startError ? <ErrorBox error={startError} /> : null}
            </form>
          </Card>

          {state.error && state.error.status !== 404 ? <ErrorBox error={state.error} onRetry={reload} /> : null}
          {state.error && state.error.status === 404 ? <ErrorBox error={state.error} /> : null}
          {postId && state.loading && state.data === null ? <Card><Loading label="Loading the post" /></Card> : null}

          {job && (job.status !== "done" || !info) ? <FetchProgress job={job} onChanged={reload} /> : null}

          {info ? <PostSummary info={info} threadMd={state.data?.thread_md ?? null} narrow={reading} onRead={() => { setFocus(null); setReading(true); }} /> : null}

          {info && info.stats.complete && !downloading && postId ? (
            <ThreadAnalysis postId={postId} analyses={state.data?.analyses ?? []} onChanged={reload}
              onOpenComment={(id) => { setFocus(id); setReading(true); }} />
          ) : null}

          {!postId && !startError ? (
            <EmptyState icon={<MessageSquareText size={28} strokeWidth={1.5} />} title="No post yet">
              Paste the address of a Reddit post above and press Fetch. The post and its comment tree are downloaded to this computer.
            </EmptyState>
          ) : null}
        </div>

        {reading && info ? <ThreadReader info={info} focus={focus} onClose={() => setReading(false)} /> : null}
      </div>
    </Page>
  );
}

function FetchProgress({ job, onChanged }: { job: Job; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const p = job.progress;
  const percent = Math.max(0, Math.min(100, p.percent ?? (job.status === "done" ? 100 : 0)));
  const stopping = job.status === "running" && job.control !== null;
  const step = job.status === "queued" ? waitingText(job)
    : stopping ? (job.control === "cancel" ? "Cancelling after the current page" : "Pausing after the current page")
    : job.status === "running" && p.phase === "media" ? `Downloading images (${num(p.media_done)} of ${num(p.media_total)})`
    : job.status === "running" ? "Downloading comments"
    : job.status === "done" ? "Finished"
    : job.status === "paused" ? "Paused"
    : job.status === "cancelled" ? "Cancelled" : "Stopped";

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

  const active = job.status === "running" || job.status === "queued";
  return (
    <Card title="Download" actions={<span data-testid="thread-job-status"><StatusBadge status={job.status} /></span>}>
      <div className="flex flex-col gap-4">
        <div>
          <div className="mb-2 flex items-baseline justify-between gap-4 text-sm">
            <span className="font-medium text-ink" data-testid="thread-job-step">{step}</span>
            <span className="tabular-nums text-muted">
              {num(p.comments_stored)}{(p.comments_expected ?? 0) > 0 ? ` of about ${num(p.comments_expected)}` : ""} comments
            </span>
          </div>
          <div role="progressbar" aria-label="Download progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}
            className="h-2.5 w-full overflow-hidden rounded-full bg-sunken">
            <div className={cx("h-full rounded-full transition-[width] duration-500",
              job.status === "failed" ? "bg-danger" : job.status === "paused" || job.status === "cancelled" ? "bg-line-strong" : "bg-accent")}
              style={{ width: `${percent}%` }} />
          </div>
        </div>
        {job.status === "paused" ? <Notice title="This download is paused">Nothing is lost. Press Resume to continue from where it stopped.</Notice> : null}
        {job.status === "failed" ? <ErrorBox message={job.error_message ?? "This download stopped with an error."} details={job.error_details} /> : null}
        {error ? <ErrorBox error={error} /> : null}
        <div className="flex flex-wrap gap-2">
          {active && !stopping ? <Button icon={<Pause size={16} aria-hidden="true" />} busy={busy === "pause"} onClick={() => void act("pause")}>Pause</Button> : null}
          {job.status === "paused" || job.status === "failed" ? <Button variant="primary" icon={<Play size={16} aria-hidden="true" />} busy={busy === "resume"} onClick={() => void act("resume")}>Resume</Button> : null}
          {active || job.status === "paused" || job.status === "failed" ? (
            <Button variant="danger" icon={<Square size={14} aria-hidden="true" />} disabled={stopping} onClick={() => setConfirmCancel(true)}>Cancel</Button>
          ) : null}
        </div>
      </div>
      <ConfirmDialog open={confirmCancel} title="Cancel this download?" confirmLabel="Cancel download" danger busy={busy === "cancel"}
        onConfirm={() => void act("cancel")} onCancel={() => setConfirmCancel(false)}>
        The comments downloaded so far are kept. You can fetch the post again later.
      </ConfirmDialog>
    </Card>
  );
}

function PostSummary({ info, threadMd, narrow, onRead }: {
  info: ThreadPostInfo; threadMd: string | null; narrow: boolean; onRead: () => void;
}) {
  const { post: p, stats: s } = info;
  return (
    <Card title="Downloaded post" actions={s.complete ? <Badge tone="accent">Ready</Badge> : <Badge tone="warn">Incomplete</Badge>}>
      <div className="flex flex-col gap-5">
        <div>
          <h2 className="text-[17px] font-semibold leading-6 text-ink" data-testid="thread-title">{p.title}</h2>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted">
            <span>r/{p.subreddit}</span>
            <span>Posted {day(p.created_utc)}</span>
            <span>{num(p.score)} upvotes</span>
            {p.flair ? <Badge>{p.flair}</Badge> : null}
            <a href={p.url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-accent-ink underline underline-offset-2">
              Open on Reddit <ExternalLink size={12} aria-hidden="true" />
            </a>
          </div>
        </div>

        {info.media.length > 0 ? (
          <section aria-label="Images" className="flex flex-col gap-2">
            <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">
              {info.media.length === 1 ? "Image" : `Images (${num(info.media.filter((m) => m.src !== null).length)} of ${num(info.media.length)} downloaded)`}
            </h3>
            <MediaGallery media={info.media} />
          </section>
        ) : null}

        <div className={cx("grid grid-cols-2 gap-3", !narrow && "md:grid-cols-4")}>
          <Stat label="In the archive" value={num(s.comments_in_archive)} note="comments, as counted by Reddit" />
          <Stat label="Downloaded" value={num(s.comments_stored)} note={s.coverage_pct === null ? "no comment count to compare"
            : s.coverage_pct > 100 ? "more than counted; the count was saved earlier" : `${s.coverage_pct}% coverage`} />
          <Stat label="After cleaning" value={num(s.comments_kept)} note={`${num(s.removed_or_deleted)} removed or deleted`} />
          <Stat label="Tree depth" value={num(s.max_depth)} note={`${num(s.top_level)} top-level comments`} />
        </div>

        {s.young ? <Notice tone="warn" title="This post is less than 3 days old">The archive may not have all of its comments yet. Fetch it again in a few days for a fuller picture.</Notice> : null}
        {s.capped && s.max_comments !== null ? <Notice title="Not every comment was downloaded">Only the first {num(s.max_comments)} comments (by time) were downloaded.</Notice> : null}
        {!s.complete ? <Notice tone="warn" title="The download did not finish">Resume or fetch again to get the remaining comments.</Notice> : null}

        <div className="flex flex-wrap items-center gap-3">
          <Button icon={<BookOpen size={16} aria-hidden="true" />} onClick={onRead}>View thread</Button>
          <span className="text-[13px] text-muted">
            {s.archive_retrieved_utc !== null ? `Archive snapshot ${dayTime(s.archive_retrieved_utc)}. ` : ""}
            {s.fetched_at !== null ? `Downloaded ${dayTime(s.fetched_at)}.` : ""}
          </span>
        </div>
        {threadMd ? <p className="break-all text-[12px] text-faint">Readable copy: <span className="font-mono">{threadMd}</span></p> : null}
      </div>
    </Card>
  );
}

/** Side reader with the post and the cleaned comment tree; `focus` scrolls to one comment. */
export function ThreadReader({ info, focus, onClose }: { info: ThreadPostInfo; focus?: string | null; onClose: () => void }) {
  const id = info.post.id;
  const comments = useLoad(() => get<{ comments: TreeComment[] }>(`/api/thread/${id}/comments`), `tree-${id}`);
  const list = useMemo(() => comments.data?.comments ?? [], [comments.data]);
  const close = useCallback(() => onClose(), [onClose]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [close]);
  useEffect(() => {
    if (focus && list.length > 0) document.getElementById(`tc-${focus}`)?.scrollIntoView({ block: "center" });
  }, [focus, list]);

  const p = info.post;
  return (
    <aside aria-label="Thread reader" className="sticky top-6 flex max-h-[calc(100vh-3rem)] w-[min(50%,600px)] shrink-0 flex-col rounded-lg border border-line bg-surface" data-testid="thread-reader">
      <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
        <span className="text-sm font-medium text-ink">Thread</span>
        <Button size="sm" variant="ghost" icon={<X size={15} aria-hidden="true" />} onClick={close}>Close</Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        <article className="flex flex-col gap-4">
          <header>
            <h2 className="text-[17px] font-semibold leading-6 text-ink">{p.title}</h2>
            <div className="mt-2 flex flex-wrap gap-x-3 text-[13px] text-muted">
              <span>{num(p.score)} upvotes</span>
              <span>{num(info.stats.comments_kept)} comments after cleaning</span>
              <span>{day(p.created_utc)}</span>
            </div>
          </header>
          <section aria-label="Post">
            <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-faint">Post</h3>
            {p.body === "[deleted]" ? <p className="text-sm italic text-faint">The post text was removed or deleted on Reddit.</p>
              : p.body === "" ? <p className="text-sm italic text-faint">{info.media.length > 0 ? "This post has no text, only the image(s) below." : "This post has no text (title or link only)."}</p>
              : <p className="whitespace-pre-wrap break-words text-sm leading-6 text-ink">{p.body}</p>}
            {info.media.length > 0 ? <div className="mt-3"><MediaGallery media={info.media} layout="column" /></div> : null}
            {p.link && info.media.length === 0 ? (
              <a href={p.link} target="_blank" rel="noreferrer noopener" className="mt-1.5 inline-flex items-center gap-1 break-all text-[13px] text-accent-ink underline underline-offset-2">
                Linked content <ExternalLink size={12} aria-hidden="true" />
              </a>
            ) : null}
          </section>
          <section aria-label="Comments">
            <h3 className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-faint">Comments</h3>
            {comments.error ? <ErrorBox error={comments.error} onRetry={comments.reload} /> : null}
            {comments.loading && comments.data === null ? <Loading label="Loading comments" lines={5} /> : null}
            {comments.data && list.length === 0 ? <p className="text-sm italic text-faint">No comments survived cleaning.</p> : null}
            <ul className="flex flex-col gap-2.5">
              {list.map((c) => (
                <li key={c.id} id={`tc-${c.id}`} style={{ marginLeft: `${Math.min(c.depth, 8) * 14}px` }}
                  className={cx("border-l-2 pl-3", focus === c.id ? "border-accent bg-accent-soft" : "border-line")}>
                  {c.placeholder ? (
                    <p className="text-[13px] italic text-faint">Removed comment (kept so the replies make sense)</p>
                  ) : (
                    <>
                      <div className="flex flex-wrap items-center gap-x-1.5 text-[12px] text-faint">
                        <span className="font-mono">{c.author ?? "unknown author"}</span>
                        {c.is_op ? <Badge tone="accent">OP</Badge> : null}
                        <span>· score {num(c.score)}</span>
                        <a href={`${p.url}_/${c.id}/`} target="_blank" rel="noreferrer noopener" className="font-mono hover:text-ink hover:underline">· {c.id}</a>
                      </div>
                      <p className="mt-0.5 whitespace-pre-wrap break-words text-sm leading-6 text-ink">{c.text}</p>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </section>
        </article>
      </div>
    </aside>
  );
}
