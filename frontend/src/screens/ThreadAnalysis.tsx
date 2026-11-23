// Thread mode steps 2 and 3: scan (with its cost first), choose what to learn, then label the
// comments with a live progress bar, the cost so far against the cap, pause and resume.

import { useEffect, useMemo, useState } from "react";
import { ChevronRight, Pause, Play, Plus, ScanSearch, Sparkles, Square } from "lucide-react";
import {
  get, post, toApiError, type Analysis, type ApiError, type Job, type LabelEstimate,
  type LabelView, type ScanEstimate,
} from "../api";
import { num } from "../lib/format";
import { Badge, Button, Card, ConfirmDialog, cx, ErrorBox, Field, inputClass, Loading, Notice, Stat, useLoad } from "../ui";
import { StatusBadge, useLiveJob, waitingText } from "./Run";

export function usd(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "unknown";
  if (value === 0) return "$0.00";
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

const FOUND_LABEL: Record<string, string> = {
  stance_debate: "Stance debate", outcome_reports: "Outcome reports", condition_linked: "Linked to conditions",
  argument_threads: "Arguments", open_questions: "Open questions",
};

const isActive = (job: Job | null | undefined) => !!job && (job.status === "queued" || job.status === "running");

export function ThreadAnalysis({ postId, analyses, onChanged, onOpenComment }: {
  postId: string; analyses: Analysis[]; onChanged: () => void; onOpenComment: (redditId: string) => void;
}) {
  const latest = analyses[0] ?? null;
  const [chosenId, setChosenId] = useState<number | null>(null);
  const [fresh, setFresh] = useState(false);          // the user asked for a new analysis
  useEffect(() => { setChosenId(null); setFresh(false); }, [postId]);
  const currentId = fresh ? null : chosenId ?? latest?.id ?? null;

  const detail = useLoad(
    () => (currentId !== null ? get<Analysis>(`/api/analyses/${currentId}`) : Promise.resolve(null)),
    `analysis-${currentId}`,
  );
  const a = detail.data;
  const job = a?.job ?? null;
  const live = useLiveJob(job, () => { detail.reload(); onChanged(); });
  const liveJob = live.job ?? job;

  if (currentId === null) {
    return <ScanStart postId={postId} onStarted={(id) => { setFresh(false); setChosenId(id); onChanged(); }}
      onCancel={latest ? () => setFresh(false) : undefined} />;
  }
  if (detail.error) return <Card title="2. Scan"><ErrorBox error={detail.error} onRetry={detail.reload} /></Card>;
  if (!a) return <Card title="2. Scan"><Loading label="Loading the analysis" /></Card>;

  const scanning = a.status === "scanning" || (liveJob?.kind === "thread_scan" && isActive(liveJob));
  const labelling = liveJob?.kind === "thread_analyze";

  return (
    <>
      <Card
        title="2. Scan"
        description={`Analysis ${a.id}, ${a.models.provider_label}: ${a.models.scan ?? "no model"}${a.models.vision ? `, vision ${a.models.vision}` : ""}`}
        actions={<Button size="sm" variant="ghost" icon={<Plus size={14} aria-hidden="true" />} disabled={isActive(liveJob)} onClick={() => setFresh(true)}>New analysis</Button>}
      >
        <div className="flex flex-col gap-5">
          {a.warnings.map((w) => <Notice key={w} tone="warn">{w}</Notice>)}
          {scanning || (liveJob?.kind === "thread_scan" && liveJob.status !== "awaiting_input" && liveJob.status !== "done") ? (
            <JobProgress job={liveJob} analysis={a} onChanged={() => { detail.reload(); onChanged(); }} />
          ) : null}
          {a.scan ? (
            <ScanResult analysis={a} editable={a.status === "awaiting_input"} onOpenComment={onOpenComment}
              onStarted={() => { detail.reload(); onChanged(); }} />
          ) : null}
        </div>
      </Card>

      {labelling || ["labelling", "paused_budget", "labelled", "done"].includes(a.status) ? (
        <Card title="3. Run" description={a.goal.text ? `Goal: ${a.goal.text}` : undefined}
          actions={liveJob ? <StatusBadge status={liveJob.status} /> : undefined}>
          <div className="flex flex-col gap-5">
            {liveJob && liveJob.kind === "thread_analyze" && liveJob.status !== "done" ? (
              <JobProgress job={liveJob} analysis={a} onChanged={() => { detail.reload(); onChanged(); }} />
            ) : null}
            {a.status === "labelled" || a.status === "done" ? <LabelSummary analysis={a} onOpenComment={onOpenComment} /> : null}
          </div>
        </Card>
      ) : null}
    </>
  );
}

function ScanStart({ postId, onStarted, onCancel }: { postId: string; onStarted: (id: number) => void; onCancel?: () => void }) {
  const est = useLoad(() => get<ScanEstimate>(`/api/thread/${postId}/scan-estimate`), `scan-est-${postId}`);
  const [budget, setBudget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  useEffect(() => { if (est.data && budget === "") setBudget(String(est.data.budget)); }, [est.data, budget]);
  const e = est.data;
  const budgetValue = Number(budget);
  const budgetError = budgetValue > 0 && budgetValue <= 100 ? null : "More than $0 and at most $100.";

  async function scan() {
    setBusy(true);
    setError(null);
    try {
      const a = await post<Analysis>(`/api/thread/${postId}/scan`, { budget_usd: budgetValue });
      onStarted(a.id);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="2. Scan" description="The AI reads the post and the most upvoted comments, then suggests what you could learn from the thread.">
      <div className="flex flex-col gap-4">
        {est.error ? <ErrorBox error={est.error} onRetry={est.reload} /> : null}
        {est.loading && !e ? <Loading label="Estimating the cost" lines={2} /> : null}
        {e ? (
          <>
            {e.problem ? (
              <Notice tone="warn" title="Not ready yet">
                {e.problem} <a href="#/settings" className="underline underline-offset-2">Open Settings</a>
              </Notice>
            ) : null}
            {e.warnings.map((w) => <Notice key={w} tone="warn">{w} <a href="#/settings" className="underline underline-offset-2">Open Settings</a></Notice>)}
            <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-[160px_1fr]">
              <dt className="text-muted">Provider</dt><dd className="text-ink">{e.models.provider_label}</dd>
              <dt className="text-muted">Scan model</dt><dd className="break-all font-mono text-[13px] text-ink">{e.models.scan ?? "not chosen"}</dd>
              {e.vision ? (
                <>
                  <dt className="text-muted">Images</dt>
                  <dd className="text-ink">{num(e.vision.images)} to describe with {e.models.vision}{e.vision.cached ? `, ${num(e.vision.cached)} already described` : ""}: about {num(e.vision.input_tokens)} input and {num(e.vision.output_tokens)} output tokens, {usd(e.vision.usd)}</dd>
                </>
              ) : null}
              {e.scan ? (
                <>
                  <dt className="text-muted">Scan</dt>
                  <dd className="text-ink">The post and the {num(e.scan.comments_sent)} most upvoted comments: about {num(e.scan.input_tokens)} input and {num(e.scan.output_tokens)} output tokens, {usd(e.scan.usd)}</dd>
                </>
              ) : null}
              <dt className="text-muted">Estimated cost</dt><dd className="font-semibold text-ink" data-testid="scan-cost">{usd(e.usd)}</dd>
            </dl>
            <div className="flex flex-wrap items-end gap-3">
              <Field label="Budget cap for this analysis (US $)" error={budgetError} className="w-60">
                {(props) => <input {...props} type="number" min={0.01} max={100} step={0.05} inputMode="decimal" className={inputClass} value={budget} onChange={(ev) => setBudget(ev.target.value)} />}
              </Field>
              <Button variant="primary" icon={<ScanSearch size={16} aria-hidden="true" />} busy={busy} disabled={!!e.problem || budgetError !== null} onClick={() => void scan()}>Scan</Button>
              {onCancel ? <Button variant="ghost" onClick={onCancel}>Back to the last analysis</Button> : null}
            </div>
            <p className="text-[13px] text-muted">The analysis pauses if its cost reaches the cap. Comment text and hashed authors are sent to {e.models.provider_label}; usernames never are.</p>
          </>
        ) : null}
        {error ? <ErrorBox error={error} /> : null}
      </div>
    </Card>
  );
}

function ScanResult({ analysis: a, editable, onOpenComment, onStarted }: {
  analysis: Analysis; editable: boolean; onOpenComment: (id: string) => void; onStarted: () => void;
}) {
  const scan = a.scan!;
  const [option, setOption] = useState(a.goal.option_id ?? scan.default_option);
  const [situation, setSituation] = useState(a.goal.user_situation ?? "");
  const [skip, setSkip] = useState(a.settings.skip_low_value);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const est = useLoad(
    () => (editable ? get<LabelEstimate>(`/api/analyses/${a.id}/estimate?skip_low_value=${skip}`) : Promise.resolve(null)),
    `label-est-${a.id}-${skip}-${editable}`,
  );
  const redditId = useCidMap(a.post_id);

  async function analyze(useDefault: boolean) {
    setBusy(useDefault ? "default" : "chosen");
    setError(null);
    try {
      await post<Analysis>(`/api/analyses/${a.id}/goal`, {
        option_id: useDefault ? scan.default_option : option, situation: situation.trim() || null, skip_low_value: skip,
      });
      onStarted();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const Cid = ({ cid }: { cid: string }) => (
    <button type="button" className="font-mono text-[12px] text-accent-ink underline underline-offset-2 hover:text-ink"
      onClick={() => redditId[cid] && onOpenComment(redditId[cid])}>{cid}</button>
  );

  return (
    <div className="flex flex-col gap-5">
      <section aria-label="Summary" className="flex flex-col gap-1.5">
        <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">What the thread is about</h3>
        <p className="text-sm leading-6 text-ink">{scan.post_summary}</p>
        <p className="text-[13px] text-muted">Main claim or question: {scan.post_main_claim}</p>
      </section>

      <section aria-label="Found" className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {Object.entries(FOUND_LABEL).map(([key, label]) => {
          const f = scan.found[key];
          const count = f ? (key === "argument_threads" ? f.approx_count ?? f.approx_comments : f.approx_comments) : 0;
          return (
            <div key={key} className={cx("rounded-md border px-3 py-2.5", f?.present ? "border-line bg-surface" : "border-dashed border-line bg-sunken")}>
              <div className="text-[12px] font-medium text-muted">{label}</div>
              <div className="mt-0.5 text-lg font-semibold tabular-nums text-ink">{f?.present ? `~${num(count)}` : "none"}</div>
              {f?.present && f.example_cids.length > 0 ? (
                <div className="mt-1 flex flex-wrap gap-1.5">{f.example_cids.slice(0, 4).map((c) => <Cid key={c} cid={c} />)}</div>
              ) : null}
            </div>
          );
        })}
      </section>

      <section aria-label="What do you want to learn" className="flex flex-col gap-3">
        <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">What do you want to learn?</h3>
        <div role="radiogroup" aria-label="Options from the scan" className="flex flex-col gap-2">
          {scan.options.map((o) => {
            const on = option === o.id;
            return (
              <label key={o.id} className={cx("flex cursor-pointer gap-3 rounded-md border px-3 py-2.5",
                on ? "border-accent bg-accent-soft" : "border-line hover:bg-sunken", !editable && "cursor-default")}>
                <input type="radio" name={`option-${a.id}`} className="mt-1 size-4 accent-[var(--accent)]" checked={on} disabled={!editable} onChange={() => setOption(o.id)} />
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-2 text-sm font-medium text-ink">
                    {o.title}{o.id === scan.default_option ? <Badge tone="accent">Suggested</Badge> : null}
                  </span>
                  <span className="mt-0.5 block text-[13px] text-muted">{o.why}</span>
                  <span className="mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-faint">Evidence: {o.evidence_cids.map((c) => <Cid key={c} cid={c} />)}</span>
                </span>
              </label>
            );
          })}
        </div>
        <p className="text-sm text-ink"><span className="font-medium">Question: </span>{scan.clarifying_question}</p>
        <Field label="My situation (optional)" hint="Anything that should shape the answer, for example what you tried or what matters to you. It is sent to the AI with the request.">
          {(props) => <textarea {...props} rows={3} disabled={!editable} className={cx(inputClass, "h-auto py-2 leading-6")} value={situation} onChange={(ev) => setSituation(ev.target.value)} />}
        </Field>
      </section>

      {editable ? (
        <section aria-label="Before you analyze" className="flex flex-col gap-3 rounded-md border border-line bg-sunken px-4 py-3">
          <label className="flex cursor-pointer items-start gap-2 text-sm text-ink">
            <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={skip} onChange={(ev) => setSkip(ev.target.checked)} />
            <span>Skip low-value comments <span className="block text-[13px] text-muted">Under 6 words, no replies and a score of 1 or less.</span></span>
          </label>
          {est.error ? <ErrorBox error={est.error} onRetry={est.reload} /> : null}
          {est.data ? (
            <p className="text-sm text-ink" data-testid="label-estimate">
              Labelling {num(est.data.to_label)} comments{est.data.cached ? ` (${num(est.data.cached)} already labelled, reused for free)` : ""}
              {est.data.skipped_low_value ? `; ${num(est.data.skipped_low_value)} skipped as low value` : ""}.{" "}
              {est.data.batches > 0 ? `${num(est.data.batches)} batch${est.data.batches === 1 ? "" : "es"}, about ${num(est.data.input_tokens)} input and ${num(est.data.output_tokens)} output tokens: ${usd(est.data.usd)}. ` : "No new model calls are needed. "}
              Spent so far {usd(est.data.spent)} of the {usd(est.data.budget)} cap.
            </p>
          ) : est.loading ? <Loading label="Estimating" lines={1} /> : null}
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" icon={<Sparkles size={16} aria-hidden="true" />} busy={busy === "chosen"} disabled={busy !== null} onClick={() => void analyze(false)}>Analyze with selected option</Button>
            <Button busy={busy === "default"} disabled={busy !== null} onClick={() => void analyze(true)}>Skip, use default</Button>
          </div>
          {error ? <ErrorBox error={error} /> : null}
        </section>
      ) : null}
    </div>
  );
}

/** Short ids (c12) to Reddit comment ids, in the same tree order the backend uses. */
function useCidMap(postId: string): Record<string, string> {
  const tree = useLoad(() => get<{ comments: { id: string }[] }>(`/api/thread/${postId}/comments`), `cids-${postId}`);
  return useMemo(() => {
    const map: Record<string, string> = {};
    (tree.data?.comments ?? []).forEach((c, i) => { map[`c${i + 1}`] = c.id; });
    return map;
  }, [tree.data]);
}

function JobProgress({ job, analysis: a, onChanged }: { job: Job | null; analysis: Analysis; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [cap, setCap] = useState(String(Math.max(a.budget * 2, a.cost.usd + 0.25).toFixed(2)));
  if (!job) return null;
  const p = job.progress;
  const percent = Math.max(0, Math.min(100, p.percent ?? 0));
  const stopping = job.status === "running" && job.control !== null;
  const budgetPause = job.status === "paused" && job.error_details === "budget";
  const spent = typeof p.usd === "number" ? p.usd : a.cost.usd;
  const step = job.status === "queued" ? waitingText(job)
    : stopping ? (job.control === "cancel" ? "Cancelling after the current batch" : "Pausing after the current batch")
    : job.status === "running" ? (p.step === "vision" ? "Describing the images" : p.step === "scan" ? "Scanning the thread"
      : p.step === "label" ? `Labelling: batch ${num(p.batches_done)} of ${num(p.batches_total)}` : "Starting")
    : budgetPause ? "Paused: the budget cap is reached" : job.status === "paused" ? "Paused"
    : job.status === "failed" ? "Stopped with an error" : job.status === "cancelled" ? "Cancelled" : "Finished";

  async function act(action: "pause" | "resume" | "cancel") {
    setBusy(action);
    setError(null);
    try {
      await post<Job>(`/api/jobs/${job!.id}/${action}`);
      onChanged();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
      setConfirmCancel(false);
    }
  }

  async function raise() {
    setBusy("raise");
    setError(null);
    try {
      await post<Analysis>(`/api/analyses/${a.id}/budget`, { budget_usd: Number(cap) });
      await post<Job>(`/api/jobs/${job!.id}/resume`);
      onChanged();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const active = job.status === "running" || job.status === "queued";
  return (
    <div className="flex flex-col gap-4" data-testid={`progress-${job.kind}`}>
      <div>
        <div className="mb-2 flex items-baseline justify-between gap-4 text-sm">
          <span className="font-medium text-ink">{step}</span>
          <span className="tabular-nums text-muted">{percent.toFixed(0)}%</span>
        </div>
        <div role="progressbar" aria-label="Analysis progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)} className="h-2.5 w-full overflow-hidden rounded-full bg-sunken">
          <div className={cx("h-full rounded-full transition-[width] duration-500", job.status === "failed" ? "bg-danger" : job.status === "paused" || job.status === "cancelled" ? "bg-line-strong" : "bg-accent")} style={{ width: `${percent}%` }} />
        </div>
      </div>
      {job.kind === "thread_analyze" ? (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
          <Stat label="Batches" value={`${num(p.batches_done)} / ${num(p.batches_total)}`} />
          <Stat label="Labels" value={num(p.labels)} note={p.to_label ? `of ${num(p.to_label)} comments${p.cached ? `, ${num(p.cached)} reused` : ""}` : undefined} />
          <Stat label="Cost so far" value={usd(spent)} note={`cap ${usd(p.budget ?? a.budget)}`} />
        </div>
      ) : (
        <p className="text-[13px] text-muted">Cost so far {usd(spent)} of the {usd(a.budget)} cap.</p>
      )}
      {budgetPause ? (
        <Notice tone="warn" title="The budget cap is reached">
          {job.error_message} The labels finished so far are kept.
        </Notice>
      ) : null}
      {budgetPause ? (
        <div className="flex flex-wrap items-end gap-3">
          <Field label="New cap (US $)" className="w-44">
            {(props) => <input {...props} type="number" min={0.01} max={100} step={0.05} inputMode="decimal" className={inputClass} value={cap} onChange={(e) => setCap(e.target.value)} />}
          </Field>
          <Button variant="primary" icon={<Play size={16} aria-hidden="true" />} busy={busy === "raise"} disabled={busy !== null || !(Number(cap) > spent)} onClick={() => void raise()}>Raise cap and resume</Button>
        </div>
      ) : null}
      {job.status === "paused" && !budgetPause ? <Notice title="Paused">Nothing is lost. Press Resume to continue.</Notice> : null}
      {job.status === "failed" ? <ErrorBox message={job.error_message ?? "This step stopped with an error."} details={job.error_details} /> : null}
      {error ? <ErrorBox error={error} /> : null}
      <div className="flex flex-wrap gap-2">
        {active && !stopping ? <Button icon={<Pause size={16} aria-hidden="true" />} busy={busy === "pause"} onClick={() => void act("pause")}>Pause</Button> : null}
        {(job.status === "paused" && !budgetPause) || job.status === "failed" ? <Button variant="primary" icon={<Play size={16} aria-hidden="true" />} busy={busy === "resume"} onClick={() => void act("resume")}>Resume</Button> : null}
        {active || job.status === "paused" || job.status === "failed" ? <Button variant="danger" icon={<Square size={14} aria-hidden="true" />} disabled={stopping} onClick={() => setConfirmCancel(true)}>Cancel</Button> : null}
      </div>
      <ConfirmDialog open={confirmCancel} title="Cancel this analysis step?" confirmLabel="Cancel it" danger busy={busy === "cancel"}
        onConfirm={() => void act("cancel")} onCancel={() => setConfirmCancel(false)}>
        Labels that are already finished stay saved and are reused by any later analysis of this post.
      </ConfirmDialog>
    </div>
  );
}

function LabelSummary({ analysis: a, onOpenComment }: { analysis: Analysis; onOpenComment: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const labels = useLoad(() => (open ? get<{ labels: LabelView[] }>(`/api/analyses/${a.id}/labels`) : Promise.resolve(null)), `labels-${a.id}-${open}`);
  const c = a.coverage;
  const names = useMemo(() => Object.fromEntries((a.entities ?? []).map((e) => [e.eid, e.name])), [a.entities]);
  if (!c) return null;
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Labelled" value={num(c.labelled)} note={`of ${num(c.to_label)} comments${c.from_cache ? `, ${num(c.from_cache)} reused` : ""}`} />
        <Stat label="Skipped" value={num(c.skipped_low_value)} note="as low value" />
        <Stat label="Checks" value={num(c.quotes_nulled + c.labels_dropped_bad_id)} note={`${num(c.quotes_nulled)} quotes not found, ${num(c.labels_dropped_bad_id)} unknown ids`} />
        <Stat label="Cost" value={usd(a.cost.usd)} note={`${num(a.cost.calls)} model calls${a.cost.estimated ? ", partly estimated" : ""}`} />
      </div>
      <p className="text-sm text-ink" data-testid="coverage-line">
        Labelled {num(c.labelled)} of {num(c.comments_total)}; skipped {num(c.skipped_low_value)} as low value
        {c.unlabelled ? `; ${num(c.unlabelled)} could not be labelled${c.failed_batches ? ` (${num(c.failed_batches)} batch${c.failed_batches === 1 ? "" : "es"} failed)` : ""}` : ""}.
        {" "}Quotes that were not exact copies of the comment were removed.
      </p>
      <div>
        <button type="button" className="inline-flex items-center gap-1.5 text-sm font-medium text-muted hover:text-ink" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          <ChevronRight size={15} className={cx("transition-transform", open && "rotate-90")} aria-hidden="true" />
          {open ? "Hide the labels" : "Show the labels"}
        </button>
        {open ? (
          <div className="mt-3 max-h-[480px] overflow-auto rounded-md border border-line">
            {labels.loading && !labels.data ? <div className="p-4"><Loading label="Loading labels" /></div> : null}
            {labels.error ? <div className="p-4"><ErrorBox error={labels.error} onRetry={labels.reload} /></div> : null}
            {labels.data ? (
              <table className="w-full text-[13px]">
                <thead className="sticky top-0 bg-surface">
                  <tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
                    <th scope="col" className="px-3 py-2 font-medium">Comment</th>
                    <th scope="col" className="px-3 py-2 font-medium">Claim</th>
                    <th scope="col" className="px-3 py-2 font-medium">Type</th>
                    <th scope="col" className="px-3 py-2 font-medium">Stances</th>
                    <th scope="col" className="px-3 py-2 font-medium">Quote</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {labels.data.labels.map((l) => (
                    <tr key={l.comment_id} className="align-top">
                      <td className="px-3 py-2">
                        <button type="button" className="font-mono text-[12px] text-accent-ink underline underline-offset-2" onClick={() => onOpenComment(l.comment_id)}>{l.cid}</button>
                        <div className="text-[11px] text-faint">↑{num(l.score)}</div>
                      </td>
                      <td className="px-3 py-2 text-ink">{l.claim}{l.relevance !== "on_topic" ? <span className="ml-1"><Badge>{l.relevance.replace(/_/g, " ")}</Badge></span> : null}</td>
                      <td className="px-3 py-2 text-muted">{l.evidence_type.replace(/_/g, " ")}</td>
                      <td className="px-3 py-2 text-muted">{l.stances.map((s) => `${names[s.eid] ?? s.eid}: ${s.position}`).join(", ") || "none"}</td>
                      <td className="px-3 py-2 italic text-muted">{l.quote ? `"${l.quote}"` : "none"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
