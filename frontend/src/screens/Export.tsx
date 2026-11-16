// Screen 5: one button per export format, open the folder, and "Copy for LLM".

import { useEffect, useRef, useState } from "react";
import { ClipboardCopy, Download, FolderSearch, RotateCcw } from "lucide-react";
import { get, post, toApiError, type ApiError, type ExportPreview, type ExportsInfo, type Job } from "../api";
import { useApp } from "../App";
import { bytes, dayTime, num } from "../lib/format";
import { Badge, Button, Card, cx, EmptyState, ErrorBox, Field, inputClass, Loading, Notice, Page, useLoad, useToast } from "../ui";

const FORMATS: Record<string, { title: string; what: string }> = {
  threads_jsonl: { title: "threads.jsonl", what: "Every thread on one line each, with scores, signals and the comment tree. For scripts and bulk upload." },
  threads_md: { title: "threads_md/", what: "One readable Markdown file per thread, comments indented by reply depth." },
  chunks: { title: "chunks/", what: "Threads packed into files that fit an LLM context window. Used by Copy for LLM below." },
  pain_candidates: { title: "pain_candidates.csv", what: "A spreadsheet of threads with at least one pain signal, with a one-line snippet." },
  prompts: { title: "research_pack/PROMPTS.md", what: "Ready-to-paste prompts for the five research lenses." },
  stats: { title: "stats.json", what: "Counts, coverage, top phrases, domains, money amounts and brand candidates." },
};

async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");   // fallback when the clipboard API is blocked
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) throw new Error("The browser did not allow copying to the clipboard.");
  }
}

export function ExportScreen() {
  const app = useApp();
  const toast = useToast();
  const sub = app.current;
  const info = useLoad(() => sub ? get<ExportsInfo>(`/api/projects/${sub}/exports`) : Promise.resolve(null), `exports-${sub}`);
  const [minScore, setMinScore] = useState("0");
  const [top, setTop] = useState("100");
  const [source, setSource] = useState<"top" | "pack">("top");
  const [compact, setCompact] = useState(false);
  const [compactSize, setCompactSize] = useState("40");
  const [preview, setPreview] = useState<ExportPreview | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [defaultsFor, setDefaultsFor] = useState<string | null>(null);
  const [running, setRunning] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [lens, setLens] = useState(1);
  const [next, setNext] = useState(0);
  const [copying, setCopying] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { setNext(0); setError(null); }, [sub]);

  const data = info.data;
  const chunks = data?.chunks ?? [];
  const position = chunks.length > 0 ? next % chunks.length : 0;
  const topValue = Number(top);
  const compactValue = Number(compactSize);
  const compactValid = !compact || (Number.isInteger(compactValue) && compactValue >= 1);
  const optionsValid = Number.isInteger(topValue) && topValue >= 1 && minScore !== "" && Number.isFinite(Number(minScore)) && compactValid;
  const compactParam = compact ? compactValue : 0;

  // large projects start with Compact switched on
  useEffect(() => {
    if (!data || !sub || info.loading || defaultsFor === sub) return;
    setDefaultsFor(sub);
    setCompact(data.compact_default > 0);
    setCompactSize(String(data.compact_default > 0 ? data.compact_default : data.compact_size));
  }, [data, sub, defaultsFor, info.loading]);

  // estimate tokens and chunks for the chosen options before anything is written
  const hasThreads = (data?.threads ?? 0) > 0;
  const ready = defaultsFor === sub;
  useEffect(() => {
    if (!sub || !hasThreads || !optionsValid || !ready) { setPreview(null); return; }
    let cancelled = false;
    setPreviewBusy(true);
    const timer = window.setTimeout(() => {
      const query = new URLSearchParams({ min_score: minScore, top: String(topValue), compact: String(compactParam), use_pack: String(source === "pack") });
      get<ExportPreview>(`/api/projects/${sub}/export-preview?${query.toString()}`)
        .then((result) => { if (!cancelled) setPreview(result); })
        .catch(() => { if (!cancelled) setPreview(null); })
        .finally(() => { if (!cancelled) setPreviewBusy(false); });
    }, 300);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [sub, hasThreads, optionsValid, ready, minScore, topValue, compactParam, source]);

  async function runExport(formats: string[] | null, label: string) {
    if (!sub || !optionsValid) return;
    setRunning(label);
    setError(null);
    try {
      const job = await post<Job>("/api/jobs", {
        kind: "export", subreddit: sub, formats, min_score: Number(minScore), top: topValue,
        use_pack: source === "pack", compact: compactParam,
      });
      for (let i = 0; i < 600; i += 1) {            // exports take seconds; wait for the result
        const state = await get<Job>(`/api/jobs/${job.id}`);
        if (state.status === "done") { toast(`${label} exported`); break; }
        if (state.status === "failed" || state.status === "cancelled") {
          throw Object.assign(new Error(state.error_message ?? "The export did not finish."), { details: state.error_details });
        }
        await new Promise((resolve) => window.setTimeout(resolve, 400));
        if (!alive.current) return;
      }
      info.reload();
    } catch (cause) {
      const parsed = toApiError(cause);
      const details = (cause as { details?: string | null }).details;
      if (cause instanceof Error && details !== undefined) { parsed.message = cause.message; parsed.details = details ?? null; }
      setError(parsed);
    } finally {
      if (alive.current) setRunning(null);
    }
  }

  async function copyNext() {
    if (!sub || chunks.length === 0 || !data) return;
    setCopying(true);
    setError(null);
    try {
      const chunk = await get<{ name: string; tokens: number; text: string }>(`/api/projects/${sub}/chunks/${chunks[position].name}`);
      const prompt = data.prompts.find((p) => p.id === lens) ?? data.prompts[0];
      await copyText(`${prompt.prompt}\n\n=== ${chunk.name} (${position + 1} of ${chunks.length}) ===\n\n${chunk.text}`);
      toast(`Copied chunk ${position + 1} of ${chunks.length} with lens ${prompt.id} (about ${num(chunk.tokens)} tokens)`);
      setNext(position + 1);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setCopying(false);
    }
  }

  async function openFolder() {
    if (!sub) return;
    setError(null);
    try {
      await post(`/api/projects/${sub}/open-exports`);
    } catch (cause) {
      setError(toApiError(cause));
    }
  }

  if (!sub) {
    return (
      <Page title="Export" subtitle="Write the files you upload or paste into an LLM.">
        <EmptyState icon={<Download size={28} strokeWidth={1.5} />} title="No project selected" action={<Button variant="primary" onClick={() => app.go("projects")}>Go to Projects</Button>}>
          Start a project first. Its export files are created here.
        </EmptyState>
      </Page>
    );
  }

  const noThreads = data !== null && data.threads === 0;
  return (
    <Page
      title={`Export: r/${sub}`}
      subtitle="Files are written to the exports folder on this computer."
      actions={<Button icon={<FolderSearch size={16} aria-hidden="true" />} onClick={() => void openFolder()}>Open exports folder</Button>}
    >
      {info.error ? <ErrorBox error={info.error} onRetry={info.reload} /> : null}
      {error ? <ErrorBox error={error} /> : null}
      {info.loading && !data ? <Card><Loading label="Loading exports" lines={4} /></Card> : null}
      {noThreads ? (
        <EmptyState icon={<Download size={28} strokeWidth={1.5} />} title="Nothing to export yet" action={<Button variant="primary" onClick={() => app.go("run")}>Open Run view</Button>}>
          This project has no threads. Exports become available when a download has finished.
        </EmptyState>
      ) : null}

      {data && !noThreads ? (
        <>
          <Card title="Options" description="These apply to the next export you start.">
            <div className="grid gap-6 md:grid-cols-[150px_150px_1fr]">
              <Field label="Min pain score" hint="Threads below this are left out.">
                {(props) => <input {...props} type="number" inputMode="decimal" className={inputClass} value={minScore} onChange={(e) => setMinScore(e.target.value)} />}
              </Field>
              <Field label="Top threads" hint="For threads_md and chunks." error={Number.isInteger(topValue) && topValue >= 1 ? null : "Enter a whole number of 1 or more."}>
                {(props) => <input {...props} type="number" min={1} inputMode="numeric" className={inputClass} value={top} disabled={source === "pack"} onChange={(e) => setTop(e.target.value)} />}
              </Field>
              <fieldset>
                <legend className="mb-1.5 text-[13px] font-medium text-ink">Threads for threads_md and chunks</legend>
                <div className="flex flex-col gap-2 text-sm">
                  <label className="flex cursor-pointer items-center gap-2">
                    <input type="radio" name="export-source" className="size-4 accent-[var(--accent)]" checked={source === "top"} onChange={() => setSource("top")} />
                    The top threads by pain score
                  </label>
                  <label className={cx("flex items-center gap-2", data.pack_size === 0 ? "text-faint" : "cursor-pointer")}>
                    <input type="radio" name="export-source" className="size-4 accent-[var(--accent)]" checked={source === "pack"} disabled={data.pack_size === 0} onChange={() => setSource("pack")} />
                    My research pack ({num(data.pack_size)} {data.pack_size === 1 ? "thread" : "threads"} ticked on the Threads screen)
                  </label>
                </div>
              </fieldset>
            </div>
            <div className="mt-6 grid gap-6 border-t border-line pt-6 md:grid-cols-[minmax(0,1fr)_170px]">
              <label className="flex cursor-pointer items-start gap-3 text-sm">
                <input type="checkbox" className="mt-1 size-4 accent-[var(--accent)]" checked={compact} onChange={(e) => setCompact(e.target.checked)} />
                <span>
                  <span className="font-medium text-ink">Compact</span>
                  <span className="block text-[13px] text-muted">
                    Keeps the post, the top comments by score, every reply by the original poster and every comment that matched a signal phrase.
                    Applies to threads.jsonl, threads_md and chunks. Recommended for large projects; this one has {num(data.comments)} comments
                    {data.compact_default > 0 ? ", so it is on by default." : "."}
                  </span>
                </span>
              </label>
              <Field label="Top comments per thread" error={compactValid ? null : "Enter a whole number of 1 or more."}>
                {(props) => <input {...props} type="number" min={1} inputMode="numeric" className={inputClass} value={compactSize} disabled={!compact} onChange={(e) => setCompactSize(e.target.value)} />}
              </Field>
            </div>
            <div className="mt-6 rounded-md border border-line bg-sunken px-4 py-3" data-testid="export-preview" aria-live="polite">
              <div className="text-[13px] font-medium text-ink">What this export will contain</div>
              {preview ? (
                <dl className={cx("mt-2 grid grid-cols-2 gap-4 text-sm md:grid-cols-4", previewBusy && "opacity-60")}>
                  <div><dt className="text-[12px] uppercase tracking-wide text-faint">Threads in chunks</dt><dd className="text-lg font-semibold tabular-nums">{num(preview.top)}</dd></div>
                  <div><dt className="text-[12px] uppercase tracking-wide text-faint">Chunks</dt><dd className="text-lg font-semibold tabular-nums">{num(preview.chunks)}</dd></div>
                  <div><dt className="text-[12px] uppercase tracking-wide text-faint">Total tokens (estimate)</dt><dd className="text-lg font-semibold tabular-nums">{num(preview.chunk_tokens)}</dd></div>
                  <div><dt className="text-[12px] uppercase tracking-wide text-faint">Comments included</dt><dd className="text-lg font-semibold tabular-nums">{num(preview.comments_shown)} <span className="text-[13px] font-normal text-muted">of {num(preview.comments_total)}</span></dd></div>
                </dl>
              ) : (
                <p className="mt-1 text-[13px] text-muted">{optionsValid ? "Calculating the size of this export." : "Fix the options above to see the size of this export."}</p>
              )}
              {preview && preview.chunk_tokens > 1_000_000 ? (
                <p className="mt-2 text-[13px] text-warn">That is a lot to paste into an assistant. Switch on Compact or lower Top threads.</p>
              ) : null}
            </div>
          </Card>

          <Card
            title="Export files"
            description={`${num(data.threads)} threads are available.`}
            actions={<Button variant="primary" icon={<Download size={16} aria-hidden="true" />} busy={running === "All files"} disabled={running !== null || !optionsValid} onClick={() => void runExport(null, "All files")}>Export all</Button>}
          >
            <ul className="flex flex-col divide-y divide-line">
              {data.formats.map((f) => {
                const meta = FORMATS[f.format] ?? { title: f.path, what: "" };
                return (
                  <li key={f.format} className="grid grid-cols-[minmax(0,1fr)_190px_96px] items-center gap-x-6 py-4 first:pt-0 last:pb-0" data-format={f.format}>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[13px] font-semibold text-ink">{meta.title}</span>
                        {f.exists ? <Badge tone="accent">Exported</Badge> : <Badge>Not exported yet</Badge>}
                      </div>
                      <p className="mt-0.5 text-[13px] text-muted">{meta.what}</p>
                    </div>
                    <div className="text-[13px] text-muted">
                      {f.exists ? (
                        <>
                          <div>{f.files > 1 ? `${num(f.files)} files, ` : ""}{bytes(f.bytes)}</div>
                          <div className="text-faint">{dayTime(f.modified)}</div>
                        </>
                      ) : null}
                    </div>
                    <Button size="sm" className="w-full" aria-label={`Export ${meta.title}`} busy={running === meta.title} disabled={running !== null || !optionsValid} onClick={() => void runExport([f.format], meta.title)}>
                      Export
                    </Button>
                  </li>
                );
              })}
            </ul>
          </Card>

          <Card title="Copy for LLM" description="Copies a prompt and the next chunk to the clipboard, ready to paste into Claude or a similar assistant.">
            {chunks.length === 0 ? (
              <EmptyState title="No chunks exported yet" action={<Button busy={running === "chunks/"} disabled={running !== null} onClick={() => void runExport(["chunks"], "chunks/")}>Export chunks/</Button>}>
                Export the chunks first. Each chunk holds as many threads as fit in about {num(data.chunk_token_limit)} tokens.
              </EmptyState>
            ) : (
              <div className="flex flex-col gap-5">
                <div className="grid gap-6 md:grid-cols-[minmax(260px,1fr)_auto] md:items-end">
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor="copy-lens" className="text-[13px] font-medium text-ink">Prompt</label>
                    <select id="copy-lens" className={inputClass} value={lens} onChange={(e) => setLens(Number(e.target.value))}>
                      {data.prompts.map((p) => <option key={p.id} value={p.id}>Lens {p.id}: {p.title}</option>)}
                    </select>
                    <p className="text-[13px] text-muted">For a new market, start with lens 1 and then lens 2.</p>
                  </div>
                  <div className="flex items-center gap-2 md:pb-6">
                    <Button variant="primary" icon={<ClipboardCopy size={16} aria-hidden="true" />} busy={copying} onClick={() => void copyNext()} data-testid="copy-next">
                      Copy chunk {position + 1} of {chunks.length}
                    </Button>
                    <Button variant="ghost" icon={<RotateCcw size={15} aria-hidden="true" />} disabled={position === 0} onClick={() => setNext(0)}>Start over</Button>
                  </div>
                </div>
                <div>
                  <h3 className="mb-2 text-[13px] font-semibold text-ink">Chunk sizes (estimated tokens, limit {num(data.chunk_token_limit)})</h3>
                  <ol className="flex flex-col gap-1.5">
                    {chunks.map((c, i) => (
                      <li key={c.name} className="flex items-center gap-3 text-[13px]">
                        <span className={cx("w-28 font-mono", i === position ? "font-semibold text-ink" : "text-muted")}>{c.name}</span>
                        <span className="h-2 flex-1 overflow-hidden rounded-full bg-sunken" aria-hidden="true">
                          <span className={cx("block h-full rounded-full", i === position ? "bg-accent" : "bg-line-strong")} style={{ width: `${Math.min(100, (100 * c.tokens) / Math.max(1, data.chunk_token_limit))}%` }} />
                        </span>
                        <span className="w-28 text-right tabular-nums text-muted">{num(c.tokens)} tokens</span>
                        <span className="w-16 text-faint">{i === position ? "next" : i < position ? "copied" : ""}</span>
                      </li>
                    ))}
                  </ol>
                </div>
                <Notice>Token counts are estimates (characters divided by 4). Run one prompt per chunk, then ask the assistant to merge its answers.</Notice>
              </div>
            )}
          </Card>
        </>
      ) : null}
    </Page>
  );
}
