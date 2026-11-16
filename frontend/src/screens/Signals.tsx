// Screen 4: edit the phrase lists and the language, and test them on a sample text.

import { useEffect, useMemo, useState } from "react";
import { FlaskConical, Hammer, Save } from "lucide-react";
import { get, post, put, toApiError, type ApiError, type Job, type SignalsData, type SignalsTestResult } from "../api";
import { useApp } from "../App";
import { num, signalLabel } from "../lib/format";
import { Highlighted, phrasePattern } from "../lib/highlight";
import { Badge, Button, Card, ErrorBox, inputClass, Loading, Notice, Page, useLoad, useToast } from "../ui";

const HELP: Record<string, string> = {
  complaint: "Frustration with how things are.",
  wish: "Asking for something that does not exist yet, or for alternatives.",
  workaround: "How people cope today: spreadsheets, manual routines.",
  willingness_to_pay: "Money, budgets, subscriptions, readiness to pay.",
  emotional_trigger: "Fear, embarrassment, burnout, desperation.",
  switching_intent: "Leaving a brand, habit or tool.",
  noise_filter: "Promotion and spam. Matching threads are tagged promo suspect and scored lower, never deleted.",
};
const LANGUAGE: Record<string, string> = { en: "English", nl: "Dutch (Nederlands)" };
const SAMPLE = "I'm so tired of doing this manually in a spreadsheet. Is there a tool for it? I'd pay $20/month, honestly it is a nightmare.";

const toText = (phrases: string[]) => phrases.join("\n");
const toList = (text: string) => text.split("\n").map((line) => line.trim()).filter(Boolean);

export function SignalsScreen() {
  const app = useApp();
  const toast = useToast();
  const [lang, setLang] = useState<string | null>(null);
  const signals = useLoad(() => get<SignalsData>(`/api/signals${lang ? `?lang=${lang}` : ""}`), `signals-${lang}`);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<"save" | "test" | "build" | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [sample, setSample] = useState(SAMPLE);
  const [result, setResult] = useState<SignalsTestResult | null>(null);
  const [needsBuild, setNeedsBuild] = useState(false);

  const data = signals.data;
  useEffect(() => {
    if (!data) return;
    const text = Object.fromEntries(data.categories.map((c) => [c, toText(data.lists[c] ?? [])]));
    setDrafts(text);
    setSaved(text);
    setResult(null);
  }, [data]);

  const categories = data?.categories ?? [];
  const lists = useMemo(() => Object.fromEntries(categories.map((c) => [c, toList(drafts[c] ?? "")])), [categories, drafts]);
  const dirty = categories.some((c) => (drafts[c] ?? "") !== (saved[c] ?? ""));
  const currentLang = data?.lang ?? "en";

  async function changeLanguage(next: string) {
    setError(null);
    try {
      await put("/api/settings", { language: next });   // builds use the language shown here
      setLang(next);
    } catch (cause) {
      setError(toApiError(cause));
    }
  }

  async function save() {
    setBusy("save");
    setError(null);
    try {
      const reply = await put<{ lists: Record<string, string[]> }>(`/api/signals?lang=${currentLang}`, { lists });
      const text = Object.fromEntries(categories.map((c) => [c, toText(reply.lists[c] ?? [])]));
      setDrafts(text);
      setSaved(text);
      setNeedsBuild(true);
      toast("Phrase lists saved");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function test() {
    setBusy("test");
    setError(null);
    try {
      setResult(await post<SignalsTestResult>("/api/signals/test", { lists, text: sample }));
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function rebuild() {
    if (!app.current) return;
    setBusy("build");
    setError(null);
    try {
      await post<Job>("/api/jobs", { kind: "build", subreddit: app.current });
      setNeedsBuild(false);
      app.go("run");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const matchedPhrases = result ? Object.values(result.matches).flatMap((hits) => Object.keys(hits)) : [];

  return (
    <Page
      title="Signals"
      subtitle="Phrases that mark a thread as worth reading. Matching is a cheap pre-filter; the LLM does the real analysis."
      actions={
        <>
          {dirty ? <Badge tone="warn">Unsaved changes</Badge> : null}
          <Button variant="primary" icon={<Save size={16} aria-hidden="true" />} busy={busy === "save"} disabled={!dirty || busy !== null} onClick={() => void save()}>Save lists</Button>
        </>
      }
    >
      {signals.error ? <ErrorBox error={signals.error} onRetry={signals.reload} /> : null}
      {error ? <ErrorBox error={error} /> : null}
      {needsBuild && !dirty ? (
        <Notice title="Saved. Threads keep their old scores until they are rebuilt.">
          {app.current ? (
            <span className="mt-2 inline-flex items-center gap-3">
              <Button size="sm" icon={<Hammer size={14} aria-hidden="true" />} busy={busy === "build"} onClick={() => void rebuild()}>Rebuild r/{app.current} now</Button>
            </span>
          ) : "Start a project to apply them."}
        </Notice>
      ) : null}

      <Card title="Language" description="Each language has its own phrase lists. The language chosen here is used when threads are built.">
        <div className="flex max-w-xs flex-col gap-1.5">
          <label htmlFor="signals-language" className="text-[13px] font-medium text-ink">Language of the subreddit</label>
          <select id="signals-language" className={inputClass} value={currentLang} disabled={signals.loading || dirty} onChange={(e) => void changeLanguage(e.target.value)}>
            {(data?.languages ?? ["en"]).map((l) => <option key={l} value={l}>{LANGUAGE[l] ?? l}</option>)}
          </select>
          {dirty ? <p className="text-[13px] text-muted">Save or undo your changes before switching language.</p> : null}
        </div>
      </Card>

      <Card title="Phrase lists" description="One phrase per line. Matching ignores upper and lower case and only counts whole words.">
        {signals.loading && !data ? <Loading label="Loading phrase lists" lines={4} /> : (
          <div className="grid gap-x-6 gap-y-5 md:grid-cols-2">
            {categories.map((category) => (
              <div key={category} className="flex flex-col gap-1.5">
                <div className="flex items-baseline justify-between gap-3">
                  <label htmlFor={`list-${category}`} className="text-[13px] font-semibold text-ink">{signalLabel(category)}</label>
                  <span className="text-[12px] text-faint">{num(lists[category]?.length ?? 0)} phrases</span>
                </div>
                <p id={`help-${category}`} className="text-[13px] text-muted">{HELP[category] ?? ""}</p>
                <textarea
                  id={`list-${category}`}
                  aria-describedby={`help-${category}`}
                  className="h-40 w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 font-mono text-[13px] leading-5 text-ink"
                  spellCheck={false}
                  value={drafts[category] ?? ""}
                  onChange={(e) => setDrafts((old) => ({ ...old, [category]: e.target.value }))}
                />
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title="Test on a sample" description="Paste any text to see which phrases match. This uses the lists as they are on screen, saved or not.">
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="signals-sample" className="text-[13px] font-medium text-ink">Sample text</label>
            <textarea id="signals-sample" className="h-28 w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 text-sm leading-6 text-ink" value={sample} onChange={(e) => { setSample(e.target.value); setResult(null); }} />
          </div>
          <div>
            <Button icon={<FlaskConical size={16} aria-hidden="true" />} busy={busy === "test"} disabled={busy !== null || sample.trim() === ""} onClick={() => void test()}>Test sample</Button>
          </div>
          {result ? (
            <div className="rounded-md border border-line bg-sunken px-4 py-3" data-testid="signals-result" aria-live="polite">
              {result.total_hits === 0 ? <p className="text-sm text-muted">No phrases matched this text.</p> : (
                <>
                  <p className="whitespace-pre-wrap break-words text-sm leading-6 text-ink"><Highlighted text={sample} pattern={phrasePattern(matchedPhrases)} /></p>
                  <ul className="mt-3 flex flex-col gap-1.5 border-t border-line pt-3 text-[13px]">
                    {Object.entries(result.matches).map(([category, hits]) => (
                      <li key={category} className="flex gap-2">
                        <span className="w-40 shrink-0 font-medium text-ink">{signalLabel(category)}</span>
                        <span className="text-muted">{Object.entries(hits).map(([phrase, n]) => (n > 1 ? `${phrase} (${n})` : phrase)).join(", ")}</span>
                      </li>
                    ))}
                  </ul>
                  {result.promo_suspect ? <p className="mt-2 text-[13px] text-warn">This text would be tagged promo suspect.</p> : null}
                </>
              )}
            </div>
          ) : null}
        </div>
      </Card>
    </Page>
  );
}
