// Screen 1: start a new project (subreddit, date range, options, estimate) and list projects.

import { useMemo, useState } from "react";
import { Calculator, FolderOpen, Play } from "lucide-react";
import { ApiError, post, toApiError, type Estimate, type Job, type Project } from "../api";
import { useApp } from "../App";
import {
  customToRange, formatRange, isoDate, presetToRange, PRESETS, rangeRequest, type PresetId,
} from "../lib/dates";
import { day, duration, num, pct } from "../lib/format";
import { Badge, Button, Card, cx, EmptyState, ErrorBox, Field, inputClass, Loading, Notice, Page } from "../ui";
import { StatusBadge } from "./Run";

const SUBREDDIT_RE = /^[A-Za-z0-9_]{2,21}$/;

export function cleanSubreddit(text: string): string {
  return text.trim().replace(/^\/?r\//i, "").replace(/\/+$/, "");
}

export function ProjectsScreen() {
  const app = useApp();
  const [subreddit, setSubreddit] = useState("");
  const [touched, setTouched] = useState(false);
  const [preset, setPreset] = useState<PresetId>("30");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [mode, setMode] = useState<"top-posts" | "all">("top-posts");
  const [minScore, setMinScore] = useState("");
  const [maxPosts, setMaxPosts] = useState("2000");
  const [maxComments, setMaxComments] = useState("1000");
  const [keepRemoved, setKeepRemoved] = useState(false);
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  const [confirmLong, setConfirmLong] = useState(false);
  const [busy, setBusy] = useState<"estimate" | "start" | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const name = cleanSubreddit(subreddit);
  const nameError = name === ""
    ? "Enter a subreddit name, for example Bookkeeping."
    : SUBREDDIT_RE.test(name) ? null
    : "Use 2 to 21 letters, numbers or underscores, for example Bookkeeping.";
  const range = useMemo(() => {
    const chosen = PRESETS.find((p) => p.id === preset);
    return chosen && chosen.days !== null ? presetToRange(chosen.days) : customToRange(since, until);
  }, [preset, since, until]);
  const rangeError = preset === "custom" && range === null
    ? "Pick a start date that is before the end date and not in the future." : null;
  const maxPostsValue = Number(maxPosts);
  const maxPostsError = mode === "top-posts" && !(Number.isInteger(maxPostsValue) && maxPostsValue >= 1)
    ? "Enter a whole number of 1 or more." : null;
  const minScoreError = minScore !== "" && !Number.isInteger(Number(minScore))
    ? "Enter a whole number, or leave this empty." : null;
  const maxCommentsValue = Number(maxComments);
  const maxCommentsError = mode === "top-posts" && !(maxComments !== "" && Number.isInteger(maxCommentsValue) && maxCommentsValue >= 0)
    ? "Enter a whole number. 0 means no limit." : null;
  const valid = !nameError && !rangeError && !maxPostsError && !minScoreError && !maxCommentsError;

  function changed() {
    setEstimate(null);
    setConfirmLong(false);
    setError(null);
  }

  function payload() {
    return {
      subreddit: name,
      ...rangeRequest(preset, since, until),
      comments_mode: mode,
      max_posts: mode === "top-posts" ? maxPostsValue : 2000,
      max_comments_per_post: mode === "top-posts" ? maxCommentsValue : 0,
      min_post_score: minScore === "" ? null : Number(minScore),
      keep_mod_removed: keepRemoved,
    };
  }

  async function runEstimate() {
    setTouched(true);
    if (!valid) return;
    setBusy("estimate");
    setError(null);
    try {
      setEstimate(await post<Estimate>("/api/estimate", payload()));
    } catch (cause) {
      setEstimate(null);
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function start() {
    setTouched(true);
    if (!valid) return;
    setBusy("start");
    setError(null);
    try {
      let known = estimate;
      if (!known) {
        known = await post<Estimate>("/api/estimate", payload());
        setEstimate(known);
      }
      if (known.over_limit && !confirmLong) return;   // the warning below asks for confirmation
      await post<Job>("/api/jobs", { kind: "fetch", ...payload(), yes: known.over_limit });
      app.select(name.toLowerCase());
      app.reloadProjects();
      app.go("run");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Page title="Projects" subtitle="A project is one subreddit and the history you downloaded for it.">
      <Card title="New project" description="Choose a subreddit and a date range, check the estimate, then start.">
        <form className="flex flex-col gap-6" onSubmit={(event) => { event.preventDefault(); void start(); }} noValidate>
          <Field label="Subreddit" error={touched ? nameError : null} hint="Name only or with r/ in front. No Reddit login is needed." className="max-w-sm">
            {(props) => (
              <div className="flex">
                <span className="inline-flex h-9 items-center rounded-l-md border border-r-0 border-line-strong bg-sunken px-3 text-sm text-muted" aria-hidden="true">r/</span>
                <input
                  {...props}
                  className={cx(inputClass, "rounded-l-none")}
                  placeholder="Bookkeeping"
                  autoComplete="off"
                  spellCheck={false}
                  value={subreddit}
                  onChange={(event) => { setSubreddit(event.target.value); changed(); }}
                  onBlur={() => setTouched(true)}
                />
              </div>
            )}
          </Field>

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1.5 text-[13px] font-medium text-ink">Date range</legend>
            <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Date range">
              {PRESETS.map((p) => (
                <label
                  key={p.id}
                  className={cx(
                    "inline-flex h-8 cursor-pointer items-center rounded-full border px-3.5 text-[13px] font-medium transition-colors",
                    "has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
                    preset === p.id ? "border-accent bg-accent-soft text-accent-ink" : "border-line-strong bg-surface text-muted hover:text-ink",
                  )}
                >
                  <input
                    type="radio"
                    name="date-preset"
                    value={p.id}
                    className="sr-only"
                    checked={preset === p.id}
                    onChange={() => { setPreset(p.id); changed(); }}
                  />
                  {p.label}
                </label>
              ))}
            </div>
            {preset === "custom" ? (
              <div className="mt-2 flex flex-wrap gap-4">
                <Field label="From" className="w-44">
                  {(props) => <input {...props} type="date" className={inputClass} value={since} max={isoDate(new Date())} onChange={(e) => { setSince(e.target.value); changed(); }} />}
                </Field>
                <Field label="To (optional)" hint="Empty means up to now." className="w-44">
                  {(props) => <input {...props} type="date" className={inputClass} value={until} max={isoDate(new Date())} onChange={(e) => { setUntil(e.target.value); changed(); }} />}
                </Field>
              </div>
            ) : null}
            <p className={cx("text-[13px]", rangeError && touched ? "text-danger" : "text-muted")} data-testid="range-preview">
              {range ? formatRange(range) : touched && rangeError ? rangeError : "Pick a start date."}
            </p>
          </fieldset>

          <div className="grid gap-6 md:grid-cols-2 xl:grid-cols-4">
            <fieldset>
              <legend className="mb-1.5 text-[13px] font-medium text-ink">Comments</legend>
              <div className="inline-flex rounded-md border border-line-strong bg-surface p-0.5" role="radiogroup" aria-label="Comments">
                {([["top-posts", "Top posts only"], ["all", "All comments"]] as const).map(([value, label]) => (
                  <label
                    key={value}
                    className={cx(
                      "inline-flex h-8 cursor-pointer items-center rounded px-3 text-[13px] font-medium",
                      "has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent",
                      mode === value ? "bg-accent-soft text-accent-ink" : "text-muted hover:text-ink",
                    )}
                  >
                    <input type="radio" name="comments-mode" value={value} className="sr-only" checked={mode === value} onChange={() => { setMode(value); changed(); }} />
                    {label}
                  </label>
                ))}
              </div>
              <p className="mt-1.5 text-[13px] text-muted">
                {mode === "top-posts"
                  ? "Stores every post, then downloads comments for the top posts only."
                  : "Downloads every comment in the range. Slow for large subreddits."}
              </p>
            </fieldset>
            <Field label="Max posts" hint="How many top posts get their comments." error={touched ? maxPostsError : null}>
              {(props) => <input {...props} type="number" min={1} inputMode="numeric" className={inputClass} value={maxPosts} disabled={mode === "all"} onChange={(e) => { setMaxPosts(e.target.value); changed(); }} />}
            </Field>
            <Field label="Max comments per post" hint="The earliest comments of each post are kept. 0 means no limit." error={touched ? maxCommentsError : null}>
              {(props) => <input {...props} type="number" min={0} inputMode="numeric" className={inputClass} value={maxComments} disabled={mode === "all"} onChange={(e) => { setMaxComments(e.target.value); changed(); }} />}
            </Field>
            <Field label="Min post score (optional)" hint="Skip comments for posts below this upvote score." error={touched ? minScoreError : null}>
              {(props) => <input {...props} type="number" inputMode="numeric" className={inputClass} placeholder="No minimum" value={minScore} onChange={(e) => { setMinScore(e.target.value); changed(); }} />}
            </Field>
          </div>

          <label className="flex max-w-2xl cursor-pointer items-start gap-3 text-sm">
            <input type="checkbox" className="mt-1 size-4 accent-[var(--accent)]" checked={keepRemoved} onChange={(e) => { setKeepRemoved(e.target.checked); changed(); }} />
            <span>
              <span className="font-medium text-ink">Keep posts removed by moderators</span>
              <span className="block text-[13px] text-muted">
                Off by default. When on, the text of a moderator-removed post is kept if the archive still has it and the post still has surviving comments.
              </span>
            </span>
          </label>

          {error ? <ErrorBox error={error} /> : null}

          {estimate ? (
            <div className="rounded-md border border-line bg-sunken px-4 py-3" data-testid="estimate">
              <div className="text-[13px] font-medium text-ink">Estimate for r/{name}</div>
              <dl className="mt-2 grid grid-cols-3 gap-4 text-sm">
                <div><dt className="text-[12px] uppercase tracking-wide text-faint">Posts</dt><dd className="text-lg font-semibold tabular-nums">{num(estimate.posts)}</dd></div>
                <div><dt className="text-[12px] uppercase tracking-wide text-faint">Comments</dt><dd className="text-lg font-semibold tabular-nums">{num(estimate.comments)}</dd></div>
                <div><dt className="text-[12px] uppercase tracking-wide text-faint">Run time</dt><dd className="text-lg font-semibold tabular-nums">up to {duration(estimate.seconds)}</dd></div>
              </dl>
              <p className="mt-2 text-[13px] text-muted">
                This is an upper limit made before the posts are known. Once the posts are downloaded, the Run screen shows a time based on the real number of comments under each post.
              </p>
              {estimate.posts === 0 ? (
                <p className="mt-2 text-[13px] text-warn">The archive reports no posts here. Check the subreddit name and the dates.</p>
              ) : null}
            </div>
          ) : null}

          {estimate?.over_limit ? (
            <Notice tone="warn" title="This run would take more than 2 hours">
              <p>Shorten the date range, lower Max posts, or use Top posts only. To run it anyway, confirm below.</p>
              <label className="mt-2 flex cursor-pointer items-center gap-2 font-medium">
                <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={confirmLong} onChange={(e) => setConfirmLong(e.target.checked)} />
                Run it anyway
              </label>
            </Notice>
          ) : null}

          <div className="flex flex-wrap items-center gap-3">
            <Button icon={<Calculator size={16} aria-hidden="true" />} busy={busy === "estimate"} disabled={busy !== null} onClick={() => void runEstimate()}>
              Estimate
            </Button>
            <Button type="submit" variant="primary" icon={<Play size={16} aria-hidden="true" />} busy={busy === "start"} disabled={busy !== null || (estimate?.over_limit === true && !confirmLong)}>
              Start
            </Button>
            <span className="text-[13px] text-muted">Start runs in the background. You can close this window and come back.</span>
          </div>
        </form>
      </Card>

      <Card title="Your projects">
        {app.projectsLoading ? <Loading label="Loading projects" /> : app.projects.length === 0 ? (
          <EmptyState icon={<FolderOpen size={28} strokeWidth={1.5} />} title="No projects yet">
            Enter a subreddit above and press Start. Its posts and comments will appear here when the download begins.
          </EmptyState>
        ) : (
          <ul className="flex flex-col divide-y divide-line">
            {app.projects.map((project) => <ProjectRow key={project.subreddit} project={project} />)}
          </ul>
        )}
      </Card>
    </Page>
  );
}

function ProjectRow({ project }: { project: Project }) {
  const app = useApp();
  const open = (route: "run" | "threads") => { app.select(project.subreddit); app.go(route); };
  return (
    <li className="flex flex-wrap items-center gap-x-6 gap-y-3 py-4 first:pt-0 last:pb-0">
      <div className="min-w-48 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-[15px] font-semibold text-ink">r/{project.subreddit}</span>
          {project.last_job ? <StatusBadge status={project.last_job.status} /> : <Badge>Imported</Badge>}
          {app.current === project.subreddit ? <Badge tone="accent">Selected</Badge> : null}
        </div>
        <div className="mt-0.5 text-[13px] text-muted">
          {project.first_post_utc !== null ? `${day(project.first_post_utc)} to ${day(project.last_post_utc)}` : "No posts stored yet"}
        </div>
      </div>
      <dl className="flex gap-6 text-sm">
        {([["Posts", num(project.posts)], ["Comments", num(project.comments)], ["Threads", num(project.threads)],
           ["Removed", pct(project.removed_posts, project.posts)]] as const).map(([label, value]) => (
          <div key={label} className="min-w-16">
            <dt className="text-[12px] uppercase tracking-wide text-faint">{label}</dt>
            <dd className="font-semibold tabular-nums text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="flex gap-2">
        <Button size="sm" onClick={() => open("run")}>Run view</Button>
        <Button size="sm" variant="primary" onClick={() => open("threads")}>Open threads</Button>
      </div>
    </li>
  );
}
