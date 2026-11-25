// Thread mode steps 4 and 5: the report (tabs, Change goal, Export, Copy for LLM) and the history
// of analyses of this post. Every comment id opens that comment in the side reader.

import { useMemo, useState, type ReactNode } from "react";
import { ClipboardCopy, FolderOpen, History, RefreshCw } from "lucide-react";
import {
  get, post, toApiError, type Analysis, type ApiError, type LabelEstimate, type LabelView,
  type ReportItem, type ReportView,
} from "../api";
import { dayTime, num } from "../lib/format";
import { Badge, Button, Card, cx, ErrorBox, Field, inputClass, Loading, Notice, useLoad, useToast } from "../ui";
import { usd } from "./ThreadAnalysis";

type Tab = "answer" | "stances" | "outcomes" | "arguments" | "analytics" | "labels";
const TABS: { id: Tab; label: string }[] = [
  { id: "answer", label: "Answer" }, { id: "stances", label: "Stances" },
  { id: "outcomes", label: "Outcomes & conditions" }, { id: "arguments", label: "Arguments" },
  { id: "analytics", label: "Analytics" }, { id: "labels", label: "Raw labels" },
];
const words = (s: string | null | undefined) => (s ?? "").replace(/_/g, " ");
const CONFIDENCE: Record<string, "accent" | "neutral" | "warn"> = { high: "accent", medium: "neutral", low: "warn" };

export function ReportCard({ analysis: a, onOpenComment, onNewAnalysis }: {
  analysis: Analysis; onOpenComment: (redditId: string) => void; onNewAnalysis: (id: number) => void;
}) {
  const toast = useToast();
  const view = useLoad(() => get<ReportView>(`/api/analyses/${a.id}/report`), `report-${a.id}-${a.updated}`);
  const [tab, setTab] = useState<Tab>("answer");
  const [changing, setChanging] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const r = view.data?.report;

  const names = useMemo(() => Object.fromEntries((r?.entities ?? []).map((e) => [e.eid, e.name])), [r]);
  const Cid = ({ cid }: { cid: string }) => (
    <button type="button" className="font-mono text-[12px] text-accent-ink underline underline-offset-2 hover:text-ink"
      onClick={() => r?.meta.comments[cid] && onOpenComment(r.meta.comments[cid])}>{cid}</button>
  );
  // comment ids inside the model's prose ("(c20, c24)") open the reader too
  const Prose = ({ text }: { text: string }) => (
    <>{text.split(/\b(c\d+)\b/).map((part, i) => (i % 2 === 1 && r?.meta.comments[part] ? <Cid key={i} cid={part} /> : part))}</>
  );
  const Cids = ({ cids, max = 12 }: { cids: string[]; max?: number }) => (
    <span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
      {cids.slice(0, max).map((c) => <Cid key={c} cid={c} />)}
      {cids.length > max ? <span className="text-[12px] text-faint">and {cids.length - max} more</span> : null}
    </span>
  );
  const Claim = ({ it }: { it: ReportItem }) => (
    <li className="text-[13px] leading-5 text-ink">
      <Cid cid={it.cid} /> <span className="text-faint">↑{num(it.score)}</span> {it.claim}
      {it.quote ? <span className="italic text-muted"> "{it.quote}"</span> : null}
    </li>
  );

  async function exportFiles() {
    setBusy("export");
    setError(null);
    try {
      const out = await post<{ dir: string }>(`/api/analyses/${a.id}/export`);
      toast(`Exported to ${out.dir}`);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function copyForLLM() {
    if (!view.data) return;
    try {
      await navigator.clipboard.writeText(view.data.llm_copy);
      toast("The report is on the clipboard, ready to paste into another AI");
    } catch {
      setError(toApiError(new Error("The browser did not allow copying to the clipboard.")));
    }
  }

  return (
    <Card title="4. Report" description={r ? `Goal: ${r.meta.goal.text ?? "not set"}` : undefined}
      actions={
        <div className="flex flex-wrap gap-2">
          <Button size="sm" icon={<RefreshCw size={14} aria-hidden="true" />} onClick={() => setChanging((v) => !v)} aria-expanded={changing}>Change goal</Button>
          <Button size="sm" icon={<FolderOpen size={14} aria-hidden="true" />} busy={busy === "export"} disabled={!r} onClick={() => void exportFiles()}>Export</Button>
          <Button size="sm" icon={<ClipboardCopy size={14} aria-hidden="true" />} disabled={!view.data} onClick={() => void copyForLLM()}>Copy report for LLM</Button>
        </div>
      }>
      <div className="flex flex-col gap-5">
        {error ? <ErrorBox error={error} /> : null}
        {changing ? <ChangeGoal analysis={a} onStarted={(id) => { setChanging(false); onNewAnalysis(id); }} /> : null}
        {view.error ? <ErrorBox error={view.error} onRetry={view.reload} /> : null}
        {view.loading && !r ? <Loading label="Loading the report" lines={5} /> : null}
        {r ? (
          <>
            <div role="tablist" aria-label="Report sections" className="flex flex-wrap gap-1 border-b border-line">
              {TABS.map((t) => (
                <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
                  className={cx("-mb-px border-b-2 px-3 py-2 text-sm font-medium",
                    tab === t.id ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink")}>
                  {t.label}
                </button>
              ))}
            </div>

            {tab === "answer" ? (
              <section role="tabpanel" aria-label="Answer" className="flex flex-col gap-4">
                {r.meta.goal.user_situation ? <p className="text-[13px] text-muted">Your situation: {r.meta.goal.user_situation}</p> : null}
                <p className="whitespace-pre-wrap text-[15px] leading-7 text-ink" data-testid="answer-summary"><Prose text={r.answer.summary} /></p>
                {r.answer.best_fit_for_situation.length > 0 ? (
                  <div className="flex flex-col gap-2">
                    <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">Best fit</h3>
                    {r.answer.best_fit_for_situation.map((f) => (
                      <div key={f.eid} className="rounded-md border border-line px-4 py-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-ink">{names[f.eid] ?? f.eid}</span>
                          <Badge tone={CONFIDENCE[f.confidence] ?? "neutral"}>{f.confidence} confidence</Badge>
                        </div>
                        <p className="mt-1 text-sm text-ink"><Prose text={f.why} /></p>
                        {f.confidence_reason ? <p className="mt-0.5 text-[13px] text-muted"><Prose text={f.confidence_reason} /></p> : null}
                        <div className="mt-2 flex flex-col gap-1 text-[13px] text-muted">
                          {f.support_cids.length ? <span>Support: <Cids cids={f.support_cids} /></span> : null}
                          {f.against_cids.length ? <span>Against: <Cids cids={f.against_cids} /></span> : null}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : null}
                {r.answer.what_would_change_this ? <p className="text-sm text-ink"><span className="font-medium">What would change this: </span><Prose text={r.answer.what_would_change_this} /></p> : null}
                <div className="flex flex-col gap-2">
                  <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">Caveats</h3>
                  <ul className="flex list-disc flex-col gap-1 pl-5 text-sm text-ink">
                    {r.answer.caveats.length ? r.answer.caveats.map((c) => <li key={c}><Prose text={c} /></li>) : <li>None noted.</li>}
                  </ul>
                </div>
                <p className="text-[13px] text-muted" data-testid="report-coverage">
                  Labelled {num(r.meta.coverage.labelled)} of {num(r.meta.coverage.comments_total)}; skipped {num(r.meta.coverage.skipped_low_value)} as low value
                  {r.meta.coverage.noise ? `; ${num(r.meta.coverage.noise)} noise left out of the counts` : ""}. Cost {usd(r.meta.cost.usd)}. Counts were computed by a program from the labels; the model wrote only the labels and this answer.
                </p>
              </section>
            ) : null}

            {tab === "stances" ? (
              <section role="tabpanel" aria-label="Stances" className="flex flex-col gap-4">
                {r.stance_by_entity.length === 0 ? <p className="text-sm text-muted">No comment took a side on any entity.</p> : null}
                {r.stance_by_entity.map((s) => (
                  <div key={s.eid} className="rounded-md border border-line px-4 py-3">
                    <div className="flex flex-wrap items-baseline justify-between gap-3">
                      <span className="font-medium text-ink">{s.name}</span>
                      <span className="text-[13px] tabular-nums text-muted">for {s.for} · against {s.against} · mixed {s.mixed} · neutral {s.neutral} · {s.personal_experience} personal experience</span>
                    </div>
                    <StanceBar parts={[["for", s.for, "bg-accent"], ["mixed", s.mixed, "bg-line-strong"], ["neutral", s.neutral, "bg-sunken"], ["against", s.against, "bg-danger"]]} />
                    <div className="mt-3 grid gap-3 md:grid-cols-2">
                      <div><h4 className="mb-1 text-[12px] font-semibold text-faint">Most upvoted for</h4><ul className="flex flex-col gap-1.5">{s.top_for.map((it) => <Claim key={it.cid} it={it} />)}{s.top_for.length === 0 ? <li className="text-[13px] text-faint">none</li> : null}</ul></div>
                      <div><h4 className="mb-1 text-[12px] font-semibold text-faint">Most upvoted against</h4><ul className="flex flex-col gap-1.5">{s.top_against.map((it) => <Claim key={it.cid} it={it} />)}{s.top_against.length === 0 ? <li className="text-[13px] text-faint">none</li> : null}</ul></div>
                    </div>
                  </div>
                ))}
              </section>
            ) : null}

            {tab === "outcomes" ? (
              <section role="tabpanel" aria-label="Outcomes and conditions" className="flex flex-col gap-4">
                {r.outcomes_by_entity.length === 0 ? <p className="text-sm text-muted">No commenter reported trying something with a result.</p> : null}
                {r.outcomes_by_entity.map((o) => (
                  <div key={o.eid} className="rounded-md border border-line px-4 py-3">
                    <div className="flex flex-wrap items-baseline justify-between gap-3">
                      <span className="font-medium text-ink">{o.name}</span>
                      <span className="text-[13px] tabular-nums text-muted">benefited {o.benefited} · no benefit {o.no_benefit} · mixed {o.mixed} · adverse {o.adverse}</span>
                    </div>
                    <ul className="mt-2 flex flex-col gap-1.5">
                      {o.reasons.map((g) => (
                        <li key={`${g.outcome}-${g.label}`} className="text-[13px] text-ink">
                          <span className="font-medium">{g.label}</span> <span className="text-muted">({words(g.outcome)}, {g.count})</span> <Cids cids={g.cids} max={8} />
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
                <h3 className="text-[12px] font-semibold uppercase tracking-wide text-faint">Conditions</h3>
                {r.condition_matrix.length === 0 ? <p className="text-sm text-muted">No comment tied a result to a condition.</p> : (
                  <Table head={["Condition", "Entity", "Benefited", "No benefit", "Mixed", "Adverse", "Comments"]}>
                    {r.condition_matrix.map((c) => (
                      <tr key={`${c.condition}-${c.eid}`} className="align-top">
                        <td className="px-3 py-2 text-ink">{c.condition}</td>
                        <td className="px-3 py-2 text-muted">{c.eid ? names[c.eid] ?? c.eid : "none"}</td>
                        {[c.benefited, c.no_benefit, c.mixed, c.adverse].map((v, i) => <td key={i} className="px-3 py-2 text-right tabular-nums">{v}</td>)}
                        <td className="px-3 py-2"><Cids cids={c.cids} max={5} /></td>
                      </tr>
                    ))}
                  </Table>
                )}
              </section>
            ) : null}

            {tab === "arguments" ? (
              <section role="tabpanel" aria-label="Arguments" className="flex flex-col gap-3">
                {r.argument_threads.length === 0 ? <p className="text-sm text-muted">No reply chain had 3 or more disputes or corrections.</p> : null}
                {r.argument_threads.map((t) => (
                  <div key={t.root_cid} className="rounded-md border border-line px-4 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-ink">{t.topic ?? "Argument"}</span>
                      <span className="text-[13px] text-muted">started at</span> <Cid cid={t.root_cid} />
                      <Badge>{t.resolved === "one_side_conceded" ? "one side conceded" : t.resolved === "no" ? "not resolved" : "unclear"}</Badge>
                    </div>
                    <p className="mt-1 text-[13px] tabular-nums text-muted">{t.participants} participants · {t.replies} replies · {t.disputes} disputes or corrections · {t.agrees} agreements</p>
                    <ul className="mt-2 flex flex-col gap-1.5">
                      {t.sides.map((s) => <li key={s.position} className="text-[13px] text-ink"><span className="font-medium">{s.position}</span> <span className="text-muted">(total upvotes {num(s.total_score)})</span> <Cids cids={s.cids} max={8} /></li>)}
                    </ul>
                  </div>
                ))}
              </section>
            ) : null}

            {tab === "analytics" ? (
              <section role="tabpanel" aria-label="Analytics" className="flex flex-col gap-5">
                <div className="grid gap-4 md:grid-cols-2">
                  <Distribution title="Sentiment (-2 to 2)" data={r.analytics.sentiment_distribution} order={["-2", "-1", "0", "1", "2"]} />
                  <Distribution title="Evidence types" data={r.analytics.evidence_type_distribution} />
                </div>
                {r.analytics.mentions.length ? (
                  <Table head={["Mentioned", "Type", "Comments", "Average sentiment"]}>
                    {r.analytics.mentions.map((m) => (
                      <tr key={m.eid}><td className="px-3 py-2 text-ink">{m.name}</td><td className="px-3 py-2 text-muted">{m.type}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{m.comments}</td><td className="px-3 py-2 text-right tabular-nums">{m.avg_sentiment}</td></tr>
                    ))}
                  </Table>
                ) : null}
                <div className="grid gap-4 md:grid-cols-2">
                  {([["for", "Most upvoted in favour"], ["against", "Most upvoted against"], ["benefited", "Most upvoted benefit reports"], ["no_benefit", "Most upvoted no-benefit reports"]] as const).map(([k, title]) => (
                    <div key={k}><h4 className="mb-1 text-[12px] font-semibold text-faint">{title}</h4>
                      <ul className="flex flex-col gap-1.5">{r.analytics.most_upvoted_claims[k].map((it) => <Claim key={it.cid} it={it} />)}{r.analytics.most_upvoted_claims[k].length === 0 ? <li className="text-[13px] text-faint">none</li> : null}</ul></div>
                  ))}
                </div>
                <div>
                  <h4 className="mb-1 text-[12px] font-semibold text-faint">Most contested</h4>
                  {r.analytics.most_contested.length === 0 ? <p className="text-[13px] text-faint">No comment had 3 or more replies that disputed or agreed with it.</p> : (
                    <ul className="flex flex-col gap-1.5">{r.analytics.most_contested.map((c) => (
                      <li key={c.cid} className="text-[13px] text-ink"><Cid cid={c.cid} /> <span className="tabular-nums text-muted">score {c.contested_score} ({c.disputes} disputes, {c.agrees} agrees, {c.replies} replies)</span> {c.claim}</li>
                    ))}</ul>
                  )}
                  <p className="mt-2 text-[12px] text-faint">Contested score = disputes / (disputes + agrees) x ln(1 + replies), over direct replies.</p>
                </div>
              </section>
            ) : null}

            {tab === "labels" ? <RawLabels analysisId={a.id} names={names} onOpenComment={onOpenComment} /> : null}
          </>
        ) : null}
      </div>
    </Card>
  );
}

function StanceBar({ parts }: { parts: [string, number, string][] }) {
  const total = parts.reduce((s, [, n]) => s + n, 0) || 1;
  return (
    <div className="mt-2 flex h-2 w-full overflow-hidden rounded-full border border-line" aria-hidden="true">
      {parts.map(([name, n, color]) => n > 0 ? <div key={name} className={color} style={{ width: `${(100 * n) / total}%` }} /> : null)}
    </div>
  );
}

function Distribution({ title, data, order }: { title: string; data: Record<string, number>; order?: string[] }) {
  // number-like keys ("0", "1") come first in a JavaScript object, so -2 and -1 need an order
  const keys = order ?? Object.keys(data);
  const max = Math.max(1, ...Object.values(data));
  return (
    <div>
      <h4 className="mb-2 text-[12px] font-semibold text-faint">{title}</h4>
      <ul className="flex flex-col gap-1">
        {keys.map((k) => [k, data[k] ?? 0] as const).map(([k, v]) => (
          <li key={k} className="grid grid-cols-[140px_1fr_40px] items-center gap-2 text-[13px]">
            <span className="text-muted">{words(k)}</span>
            <span className="h-2 rounded-full bg-sunken"><span className="block h-2 rounded-full bg-accent" style={{ width: `${(100 * v) / max}%` }} /></span>
            <span className="text-right tabular-nums text-ink">{v}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-[13px]">
        <thead><tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
          {head.map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
        </tr></thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

function RawLabels({ analysisId, names, onOpenComment }: { analysisId: number; names: Record<string, string>; onOpenComment: (id: string) => void }) {
  const labels = useLoad(() => get<{ labels: LabelView[] }>(`/api/analyses/${analysisId}/labels`), `labels-${analysisId}`);
  if (labels.error) return <ErrorBox error={labels.error} onRetry={labels.reload} />;
  if (!labels.data) return <Loading label="Loading labels" />;
  return (
    <div className="max-h-[560px] overflow-auto rounded-md border border-line" role="tabpanel" aria-label="Raw labels">
      <table className="w-full text-[13px]">
        <thead className="sticky top-0 bg-surface">
          <tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
            {["Comment", "Claim", "Type", "Stances", "Outcome", "Reply", "Quote"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {labels.data.labels.map((l) => (
            <tr key={l.comment_id} className="align-top">
              <td className="px-3 py-2">
                <button type="button" className="font-mono text-[12px] text-accent-ink underline underline-offset-2" onClick={() => onOpenComment(l.comment_id)}>{l.cid}</button>
                <div className="text-[11px] text-faint">↑{num(l.score)}{l.is_op ? " · OP" : ""}</div>
              </td>
              <td className="px-3 py-2 text-ink">{l.claim}{l.relevance !== "on_topic" ? <span className="ml-1"><Badge>{words(l.relevance)}</Badge></span> : null}</td>
              <td className="px-3 py-2 text-muted">{words(l.evidence_type)}</td>
              <td className="px-3 py-2 text-muted">{l.stances.map((s) => `${names[s.eid] ?? s.eid}: ${s.position}`).join(", ") || "none"}</td>
              <td className="px-3 py-2 text-muted">{l.outcome.type !== "none" ? `${words(l.outcome.type)}${l.outcome.eid ? ` (${names[l.outcome.eid] ?? l.outcome.eid})` : ""}` : "none"}</td>
              <td className="px-3 py-2 text-muted">{l.reply_relation.type !== "none" ? words(l.reply_relation.type) : ""}</td>
              <td className="px-3 py-2 italic text-muted">{l.quote ? `"${l.quote}"` : "none"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ChangeGoal({ analysis: a, onStarted }: { analysis: Analysis; onStarted: (id: number) => void }) {
  const options = a.scan?.options ?? [];
  const [option, setOption] = useState(options.find((o) => o.id !== a.goal.option_id)?.id ?? options[0]?.id ?? "");
  const [situation, setSituation] = useState(a.goal.user_situation ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const est = useLoad(() => get<LabelEstimate>(`/api/analyses/${a.id}/estimate`), `goal-est-${a.id}`);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const next = await post<Analysis>(`/api/analyses/${a.id}/change-goal`, { option_id: option, situation: situation.trim() || null });
      onStarted(next.id);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Change goal" className="flex flex-col gap-3 rounded-md border border-line bg-sunken px-4 py-3">
      <p className="text-sm text-ink">Pick another goal. The scan and every label are reused; only the answer is written again.</p>
      <div role="radiogroup" aria-label="New goal" className="flex flex-col gap-1.5">
        {options.map((o) => (
          <label key={o.id} className="flex cursor-pointer items-start gap-2 text-sm text-ink">
            <input type="radio" name={`change-${a.id}`} className="mt-1 size-4 accent-[var(--accent)]" checked={option === o.id} onChange={() => setOption(o.id)} />
            <span>{o.title}{o.id === a.goal.option_id ? <span className="ml-1 text-[12px] text-faint">(current)</span> : null}</span>
          </label>
        ))}
      </div>
      <Field label="My situation (optional)">
        {(props) => <textarea {...props} rows={2} className={cx(inputClass, "h-auto py-2 leading-6")} value={situation} onChange={(e) => setSituation(e.target.value)} />}
      </Field>
      {est.data ? (
        <p className="text-[13px] text-muted" data-testid="change-goal-cost">
          Cost: about {usd(est.data.total_usd)} for the answer ({num(est.data.synthesize.input_tokens)} input and {num(est.data.synthesize.output_tokens)} output tokens){est.data.new ? `, plus ${num(est.data.new)} comments that still need labels` : ""}.
        </p>
      ) : null}
      {error ? <ErrorBox error={error} /> : null}
      <div><Button variant="primary" busy={busy} disabled={!option} onClick={() => void start()}>Write a new answer</Button></div>
    </section>
  );
}

export function HistoryCard({ analyses, current, onSelect }: { analyses: Analysis[]; current: number | null; onSelect: (id: number) => void }) {
  if (analyses.length === 0) return null;
  return (
    <Card title="5. History" description="Past analyses of this post. Choose one to see its report.">
      <div className="overflow-x-auto">
        <table className="w-full text-[13px]">
          <thead><tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
            {["", "Goal", "Model", "Date", "Cost", "Status"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}
          </tr></thead>
          <tbody className="divide-y divide-line">
            {analyses.map((h) => (
              <tr key={h.id} className={cx("align-top", h.id === current ? "bg-accent-soft" : "hover:bg-sunken")}>
                <td className="px-3 py-2">
                  <Button size="sm" variant={h.id === current ? "secondary" : "ghost"} icon={<History size={13} aria-hidden="true" />} disabled={h.id === current} onClick={() => onSelect(h.id)}>
                    {h.id === current ? "Shown" : `Show ${h.id}`}
                  </Button>
                </td>
                <td className="px-3 py-2 text-ink">{h.goal.text ?? "not chosen yet"}{h.settings.based_on ? <span className="ml-1 text-[12px] text-faint">(new goal for {h.settings.based_on})</span> : null}</td>
                <td className="break-all px-3 py-2 font-mono text-[12px] text-muted">{h.models.label}</td>
                <td className="whitespace-nowrap px-3 py-2 text-muted">{dayTime(h.created)}</td>
                <td className="px-3 py-2 tabular-nums text-ink">{usd(h.cost.usd)}</td>
                <td className="px-3 py-2"><Badge tone={h.status === "done" ? "accent" : h.status === "failed" ? "danger" : h.status === "paused_budget" ? "warn" : "neutral"}>{words(h.status)}</Badge></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Notice>A new goal reuses the scan and the labels, so it costs only the answer.</Notice>
    </Card>
  );
}
