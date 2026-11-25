// Screen 3: thread table with sorting, filters and full-text search, plus a reader panel.

import { useEffect, useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown, ExternalLink, MessagesSquare, Search, Sparkles, X } from "lucide-react";
import { get, post, toApiError, type ApiError, type ThreadDetail, type ThreadList, type ThreadRow } from "../api";
import { useApp } from "../App";
import { day, num, signalLabel } from "../lib/format";
import { Highlighted, phrasePattern } from "../lib/highlight";
import { Badge, Button, Card, cx, EmptyState, ErrorBox, inputClass, Loading, Page, useLoad } from "../ui";

const PAGE_SIZE = 50;
type SortKey = "score" | "upvotes" | "comments" | "created" | "title";

// with the reader open the table is narrow, so it keeps only the essential columns
const HIDDEN_WHEN_READING: SortKey[] = ["upvotes", "created"];

const COLUMNS: { key: SortKey; label: string; numeric: boolean }[] = [
  { key: "title", label: "Thread", numeric: false },
  { key: "score", label: "Pain score", numeric: true },
  { key: "upvotes", label: "Upvotes", numeric: true },
  { key: "comments", label: "Comments", numeric: true },
  { key: "created", label: "Posted", numeric: false },
];

export function ThreadsScreen() {
  const app = useApp();
  const sub = app.current;
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [signal, setSignal] = useState("");
  const [minScore, setMinScore] = useState("");
  const [flair, setFlair] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [packOnly, setPackOnly] = useState(false);
  const [sort, setSort] = useState<SortKey>("score");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [pack, setPack] = useState<Set<string>>(new Set());
  const [packError, setPackError] = useState<ApiError | null>(null);

  // search as you type, after a short pause
  useEffect(() => {
    const timer = window.setTimeout(() => { setQuery(search.trim()); setPage(0); }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);
  useEffect(() => { setPage(0); setOpenId(null); }, [sub]);

  const params = new URLSearchParams({ sort, order, limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) });
  if (query) params.set("q", query);
  if (signal) params.set("signal", signal);
  if (minScore !== "" && Number.isFinite(Number(minScore))) params.set("min_score", minScore);
  if (flair) params.set("flair", flair);
  if (from) params.set("date_from", from);
  if (to) params.set("date_to", to);
  if (packOnly) params.set("pack_only", "true");
  const key = `${sub}?${params.toString()}`;
  const threads = useLoad(
    () => sub ? get<ThreadList>(`/api/projects/${sub}/threads?${params.toString()}`) : Promise.resolve(null),
    key,
  );
  const data = threads.data;
  useEffect(() => { if (data) setPack(new Set(data.pack)); }, [data]);

  const filtered = Boolean(query || signal || minScore || flair || from || to || packOnly);
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  function clearFilters() {
    setSearch(""); setQuery(""); setSignal(""); setMinScore(""); setFlair(""); setFrom(""); setTo(""); setPackOnly(false); setPage(0);
  }

  function sortBy(column: SortKey) {
    if (sort === column) setOrder((o) => (o === "asc" ? "desc" : "asc"));
    else { setSort(column); setOrder(column === "title" ? "asc" : "desc"); }
    setPage(0);
  }

  async function togglePack(id: string, include: boolean) {
    if (!sub) return;
    setPackError(null);
    setPack((old) => { const next = new Set(old); if (include) next.add(id); else next.delete(id); return next; });
    try {
      const result = await post<{ thread_ids: string[] }>(`/api/projects/${sub}/pack`, include ? { add: [id] } : { remove: [id] });
      setPack(new Set(result.thread_ids));
    } catch (cause) {
      setPackError(toApiError(cause));
      threads.reload();
    }
  }

  if (!sub) {
    return (
      <Page title="Threads" subtitle="Read and pick the threads worth analysing.">
        <EmptyState icon={<MessagesSquare size={28} strokeWidth={1.5} />} title="No project selected" action={<Button variant="primary" onClick={() => app.go("projects")}>Go to Projects</Button>}>
          Start a project first. Its threads will be listed here.
        </EmptyState>
      </Page>
    );
  }

  return (
    <Page
      title={`Threads: r/${sub}`}
      subtitle="Sorted by pain score. The score is a phrase-matching pre-filter, not an analysis."
      actions={
        <>
          <span className="text-sm text-muted" data-testid="pack-count">Research pack: {num(pack.size)} {pack.size === 1 ? "thread" : "threads"}</span>
          <Button size="sm" onClick={() => app.go("export")}>Go to Export</Button>
        </>
      }
    >
      <Card>
        <div className="flex flex-col gap-4">
          <div className="grid gap-3 md:grid-cols-[minmax(220px,2fr)_1fr_1fr_110px]">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="thread-search" className="text-[13px] font-medium text-ink">Search text</label>
              <div className="relative">
                <Search size={16} className="pointer-events-none absolute left-3 top-2.5 text-faint" aria-hidden="true" />
                <input id="thread-search" type="search" className={cx(inputClass, "pl-9")} placeholder="Words in titles, posts and comments" value={search} onChange={(e) => setSearch(e.target.value)} />
              </div>
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="filter-signal" className="text-[13px] font-medium text-ink">Signal type</label>
              <select id="filter-signal" className={inputClass} value={signal} onChange={(e) => { setSignal(e.target.value); setPage(0); }}>
                <option value="">Any signal</option>
                {(data?.signal_types ?? []).map((s) => <option key={s} value={s}>{signalLabel(s)}</option>)}
                <option value="promo_suspect">Promo suspect</option>
              </select>
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="filter-flair" className="text-[13px] font-medium text-ink">Flair</label>
              <select id="filter-flair" className={inputClass} value={flair} onChange={(e) => { setFlair(e.target.value); setPage(0); }}>
                <option value="">Any flair</option>
                {(data?.flairs ?? []).map((f) => <option key={f} value={f}>{f}</option>)}
                <option value="(none)">No flair</option>
              </select>
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="filter-score" className="text-[13px] font-medium text-ink">Min score</label>
              <input id="filter-score" type="number" inputMode="decimal" className={inputClass} placeholder="0" value={minScore} onChange={(e) => { setMinScore(e.target.value); setPage(0); }} />
            </div>
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="filter-from" className="text-[13px] font-medium text-ink">Posted from</label>
              <input id="filter-from" type="date" className={cx(inputClass, "w-40")} value={from} onChange={(e) => { setFrom(e.target.value); setPage(0); }} />
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="filter-to" className="text-[13px] font-medium text-ink">Posted to</label>
              <input id="filter-to" type="date" className={cx(inputClass, "w-40")} value={to} onChange={(e) => { setTo(e.target.value); setPage(0); }} />
            </div>
            <label className="flex h-9 cursor-pointer items-center gap-2 text-sm text-ink">
              <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={packOnly} onChange={(e) => { setPackOnly(e.target.checked); setPage(0); }} />
              Research pack only
            </label>
            {filtered ? <Button size="sm" variant="ghost" icon={<X size={14} aria-hidden="true" />} onClick={clearFilters}>Clear filters</Button> : null}
            <span className="ml-auto text-sm text-muted" aria-live="polite" data-testid="thread-count">
              {data ? `${num(data.total)} ${data.total === 1 ? "thread" : "threads"}` : ""}
            </span>
          </div>
        </div>
      </Card>

      {packError ? <ErrorBox error={packError} /> : null}
      {threads.error ? <ErrorBox error={threads.error} onRetry={threads.reload} /> : null}

      <div className="flex min-h-0 items-start gap-6">
        <section className="min-w-0 flex-1 rounded-lg border border-line bg-surface" aria-label="Threads">
          {threads.loading && data === null ? <div className="p-6"><Loading label="Loading threads" lines={6} /></div> : null}
          {data && data.total === 0 ? (
            <div className="p-6">
              {filtered ? (
                <EmptyState title="No threads match these filters" action={<Button onClick={clearFilters}>Clear filters</Button>}>
                  Try fewer words, another signal type, or a wider date range.
                </EmptyState>
              ) : (
                <EmptyState icon={<MessagesSquare size={28} strokeWidth={1.5} />} title="No threads built yet" action={<Button variant="primary" onClick={() => app.go("run")}>Open Run view</Button>}>
                  Threads appear when a download finishes and its posts are cleaned and scored.
                </EmptyState>
              )}
            </div>
          ) : null}
          {data && data.total > 0 ? (
            <>
              <div className={cx("overflow-x-auto", threads.loading && "opacity-60")}>
                <table className="w-full border-collapse text-sm">
                  <thead>
                    <tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
                      <th scope="col" className="w-10 px-3 py-2.5 font-medium"><span className="sr-only">In research pack</span></th>
                      {COLUMNS.filter((c) => openId === null || !HIDDEN_WHEN_READING.includes(c.key)).map((c) => (
                        <th key={c.key} scope="col" aria-sort={sort === c.key ? (order === "asc" ? "ascending" : "descending") : "none"} className={cx("whitespace-nowrap px-3 py-2.5 font-medium", c.numeric && "text-right")}>
                          <button type="button" className="inline-flex items-center gap-1 whitespace-nowrap uppercase tracking-wide hover:text-ink" onClick={() => sortBy(c.key)}>
                            {c.label}
                            {sort === c.key ? (order === "asc" ? <ArrowUp size={13} aria-hidden="true" /> : <ArrowDown size={13} aria-hidden="true" />) : <ArrowUpDown size={13} className="opacity-40" aria-hidden="true" />}
                          </button>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((t) => (
                      <Row key={t.id} thread={t} open={openId === t.id} inPack={pack.has(t.id)} compact={openId !== null}
                        onOpen={() => setOpenId(t.id)} onPack={(v) => void togglePack(t.id, v)} />
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-3 text-sm text-muted">
                <span>Page {page + 1} of {pages}</span>
                <div className="flex gap-2">
                  <Button size="sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Previous</Button>
                  <Button size="sm" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>Next</Button>
                </div>
              </div>
            </>
          ) : null}
        </section>

        {openId ? (
          <Reader id={openId} query={query} inPack={pack.has(openId)} onPack={(v) => void togglePack(openId, v)} onClose={() => setOpenId(null)} />
        ) : null}
      </div>
    </Page>
  );
}

function Row({ thread, open, inPack, compact, onOpen, onPack }: {
  thread: ThreadRow; open: boolean; inPack: boolean; compact: boolean; onOpen: () => void; onPack: (include: boolean) => void;
}) {
  return (
    <tr className={cx("border-b border-line last:border-b-0", open ? "bg-accent-soft" : "hover:bg-sunken")}>
      <td className="px-3 py-3 align-top">
        <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={inPack} aria-label={`Add "${thread.title}" to the research pack`} onChange={(e) => onPack(e.target.checked)} />
      </td>
      <td className="max-w-0 px-3 py-3 align-top" style={{ width: "100%" }}>
        <button type="button" className="block w-full text-left" aria-expanded={open} onClick={onOpen}>
          <span className="line-clamp-2 font-medium text-ink">{thread.title}</span>
        </button>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {thread.flair ? <Badge>{thread.flair}</Badge> : null}
          {(compact ? thread.signals.slice(0, 2) : thread.signals).map((s) => <Badge key={s} tone="accent">{signalLabel(s)}</Badge>)}
          {compact && thread.signals.length > 2 ? <Badge tone="accent">+{thread.signals.length - 2}</Badge> : null}
          {thread.promo_suspect ? <Badge tone="warn">Promo suspect</Badge> : null}
          {thread.op_reply_count >= 2 ? <Badge>OP replied {thread.op_reply_count} times</Badge> : null}
        </div>
      </td>
      <td className="px-3 py-3 text-right align-top font-semibold tabular-nums text-ink">{thread.score.toFixed(1)}</td>
      {compact ? null : <td className="px-3 py-3 text-right align-top tabular-nums text-muted">{num(thread.upvotes)}</td>}
      <td className="px-3 py-3 text-right align-top tabular-nums text-muted">{num(thread.num_comments)}</td>
      {compact ? null : <td className="whitespace-nowrap px-3 py-3 align-top text-muted">{day(thread.created_utc)}</td>}
    </tr>
  );
}

function Reader({ id, query, inPack, onPack, onClose }: {
  id: string; query: string; inPack: boolean; onPack: (include: boolean) => void; onClose: () => void;
}) {
  const thread = useLoad(() => get<ThreadDetail>(`/api/threads/${id}`), `thread-${id}`);
  const t = thread.data;
  const pattern = useMemo(() => {
    if (!t) return null;
    const phrases = Object.entries(t.matched_signals).flatMap(([, hits]) => Object.keys(hits));
    return phrasePattern([...phrases, ...query.split(/\s+/).filter((w) => w.length > 1)]);
  }, [t, query]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <aside aria-label="Thread reader" className="sticky top-6 flex max-h-[calc(100vh-3rem)] w-[min(50%,600px)] shrink-0 flex-col rounded-lg border border-line bg-surface" data-testid="reader">
      <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
        <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-ink">
          <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={inPack} onChange={(e) => onPack(e.target.checked)} />
          In research pack
        </label>
        <div className="flex items-center gap-1">
          {/* thread mode: the post is already downloaded, so the Thread tab opens at step 2 */}
          <Button size="sm" icon={<Sparkles size={14} aria-hidden="true" />} onClick={() => { window.location.hash = `/thread?post=${id}`; }}>Analyze with AI</Button>
          <Button size="sm" variant="ghost" icon={<X size={15} aria-hidden="true" />} onClick={onClose}>Close</Button>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {thread.error ? <ErrorBox error={thread.error} onRetry={thread.reload} /> : null}
        {thread.loading && !t ? <Loading label="Loading thread" lines={5} /> : null}
        {t ? (
          <article className="flex flex-col gap-4">
            <header>
              <h2 className="text-[17px] font-semibold leading-6 text-ink"><Highlighted text={t.title} pattern={pattern} /></h2>
              <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted">
                <span>Pain score {t.score.toFixed(1)}</span>
                <span>{num(t.upvotes)} upvotes</span>
                <span>{num(t.num_comments)} comments</span>
                <span>{day(t.created_utc)}</span>
                {t.flair ? <Badge>{t.flair}</Badge> : null}
                <a href={t.url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-accent-ink underline underline-offset-2">
                  Open on Reddit <ExternalLink size={12} aria-hidden="true" />
                </a>
              </div>
              {t.removed_by ? <p className="mt-2 text-[13px] text-warn">This post was removed ({t.removed_by.replace(/_/g, " ")}). Its text was kept because comments survive.</p> : null}
            </header>

            {Object.keys(t.matched_signals).length > 0 ? (
              <dl className="flex flex-col gap-1.5 rounded-md border border-line bg-sunken px-3 py-2.5 text-[13px]">
                {Object.entries(t.matched_signals).map(([category, hits]) => (
                  <div key={category} className="flex gap-2">
                    <dt className="w-36 shrink-0 font-medium text-ink">{signalLabel(category)}</dt>
                    <dd className="text-muted">{Object.entries(hits).map(([phrase, n]) => (n > 1 ? `${phrase} (${n})` : phrase)).join(", ")}</dd>
                  </div>
                ))}
              </dl>
            ) : <p className="text-[13px] text-faint">No signal phrases matched in this thread.</p>}

            <section aria-label="Post">
              <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-faint">Post</h3>
              {t.body === "[deleted]" ? <p className="text-sm italic text-faint">The post text was removed or deleted on Reddit.</p>
                : t.body === "" ? <p className="text-sm italic text-faint">This post has no text (title or link only).</p>
                : <p className="whitespace-pre-wrap break-words text-sm leading-6 text-ink"><Highlighted text={t.body} pattern={pattern} /></p>}
            </section>

            <section aria-label="Comments">
              <h3 className="mb-2 text-[12px] font-semibold uppercase tracking-wide text-faint">Comments ({num(t.num_comments)})</h3>
              {t.comments.length === 0 ? <p className="text-sm italic text-faint">No comments survived cleaning.</p> : (
                <ul className="flex flex-col gap-2.5">
                  {t.comments.map((c) => (
                    <li key={c.id} style={{ marginLeft: `${Math.min(c.depth, 8) * 14}px` }} className="border-l-2 border-line pl-3">
                      {c.author === null && c.text === "[deleted parent]" ? (
                        <p className="text-[13px] italic text-faint">Removed comment (kept so the replies make sense)</p>
                      ) : (
                        <>
                          <div className="text-[12px] text-faint">
                            <span className="font-mono">{c.author ?? "unknown author"}</span>
                            {typeof c.score === "number" ? <span> · score {num(c.score)}</span> : null}
                          </div>
                          <p className="mt-0.5 whitespace-pre-wrap break-words text-sm leading-6 text-ink"><Highlighted text={c.text} pattern={pattern} /></p>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </article>
        ) : null}
      </div>
    </aside>
  );
}
