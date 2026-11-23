// Settings: the AI provider used by thread mode. The API key goes to Windows Credential Manager
// through the backend and is never shown again; only its last four characters are.

import { useEffect, useMemo, useState } from "react";
import { KeyRound, PlugZap, RefreshCw, Save, Trash2 } from "lucide-react";
import {
  del, get, post, put, toApiError, type AIModelEntry, type AIModelInfo, type AIModelList,
  type AISettingsView, type AISlot, type AITestResult, type ApiError, type JsonMode,
} from "../api";
import { day, num } from "../lib/format";
import { Badge, Button, Card, cx, ErrorBox, Field, inputClass, Loading, Notice, useLoad, useToast } from "../ui";

type Slots = Record<AISlot, string>;
type ModelForm = Record<string, { context_length: string; input_per_m: string; output_per_m: string; json_mode: JsonMode; vision: "" | "yes" | "no" }>;

interface Draft {
  provider: string;
  baseUrl: string;
  slots: Slots;
  oneModel: boolean;
  models: ModelForm;
  parallel: string;
  budget: string;
  skip: boolean;
}

const SLOT_LABEL: Record<AISlot, string> = { scan: "Scan", label: "Label", synthesize: "Synthesize", vision: "Vision" };
const MODE_LABEL: Record<JsonMode, string> = {
  auto: "Automatic", json_schema: "JSON schema", json_object: "JSON mode", prompt: "Plain prompt",
};

function money(value: number | null | undefined): string {
  if (typeof value !== "number") return "not set";
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

function draftFor(view: AISettingsView, providerId: string): Draft {
  const p = view.providers.find((x) => x.id === providerId) ?? view.providers[0];
  const slots: Slots = { scan: p.slots.scan ?? "", label: p.slots.label ?? "", synthesize: p.slots.synthesize ?? "", vision: p.slots.vision ?? "" };
  const models: ModelForm = {};
  for (const [id, m] of Object.entries(p.models)) {
    models[id] = {
      context_length: m.context_length !== undefined ? String(m.context_length) : "",
      input_per_m: m.input_per_m !== undefined ? String(m.input_per_m) : "",
      output_per_m: m.output_per_m !== undefined ? String(m.output_per_m) : "",
      json_mode: m.json_mode ?? "auto",
      vision: m.vision === undefined ? "" : m.vision ? "yes" : "no",
    };
  }
  const oneModel = (!slots.label || slots.label === slots.scan) && (!slots.synthesize || slots.synthesize === slots.scan);
  return {
    provider: p.id, baseUrl: p.base_url, slots, oneModel, models,
    parallel: String(view.parallel_batches), budget: String(view.budget_usd), skip: view.skip_low_value,
  };
}

function body(d: Draft) {
  const slots: Record<string, string | null> = d.oneModel
    ? { scan: d.slots.scan || null, label: null, synthesize: null, vision: d.slots.vision || null }
    : { scan: d.slots.scan || null, label: d.slots.label || null, synthesize: d.slots.synthesize || null, vision: d.slots.vision || null };
  const models: Record<string, AIModelEntry> = {};
  for (const [id, m] of Object.entries(d.models)) {
    const entry: AIModelEntry = {};
    if (m.context_length.trim() !== "") entry.context_length = Number(m.context_length);
    if (m.input_per_m.trim() !== "") entry.input_per_m = Number(m.input_per_m);
    if (m.output_per_m.trim() !== "") entry.output_per_m = Number(m.output_per_m);
    if (m.json_mode !== "auto") entry.json_mode = m.json_mode;
    if (m.vision !== "") entry.vision = m.vision === "yes";
    if (Object.keys(entry).length > 0) models[id] = entry;
  }
  return {
    provider: d.provider, base_url: d.baseUrl, slots, models,
    parallel_batches: Number(d.parallel), budget_usd: Number(d.budget), skip_low_value: d.skip,
  };
}

export function AIProviderSettings() {
  const toast = useToast();
  const settings = useLoad(() => get<AISettingsView>("/api/ai/settings"), "ai-settings");
  const [view, setView] = useState<AISettingsView | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saved, setSaved] = useState<string>("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [test, setTest] = useState<AITestResult | null>(null);
  const [testError, setTestError] = useState<ApiError | null>(null);
  const [catalogTick, setCatalogTick] = useState(0);

  useEffect(() => {
    if (settings.data) {
      setView(settings.data);
      const d = draftFor(settings.data, settings.data.provider);
      setDraft(d);
      setSaved(JSON.stringify(body(d)));
    }
  }, [settings.data]);

  const provider = view && draft ? view.providers.find((p) => p.id === draft.provider) ?? null : null;
  const hasCatalog = provider?.has_catalog === true;
  const catalog = useLoad(
    () => (hasCatalog ? get<AIModelList>(`/api/ai/models${catalogTick > 0 ? "?refresh=true" : ""}`) : Promise.resolve(null)),
    `ai-models-${hasCatalog}-${catalogTick}`,
  );
  const known = useMemo(() => new Map((catalog.data?.models ?? []).map((m) => [m.id, m])), [catalog.data]);

  if (settings.error) return <Card title="AI provider"><ErrorBox error={settings.error} onRetry={settings.reload} /></Card>;
  if (!view || !draft || !provider) return <Card title="AI provider"><Loading label="Loading AI settings" lines={4} /></Card>;

  const set = (change: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...change } : d));
  const setSlot = (slot: AISlot, value: string) => setDraft((d) => (d ? { ...d, slots: { ...d.slots, [slot]: value } } : d));
  // a half-typed search is not a model yet: list ids that are known, saved or already described
  const savedSlots = new Set(Object.values(provider.slots).filter(Boolean) as string[]);
  const usedModels = [...new Set((draft.oneModel ? [draft.slots.scan, draft.slots.vision] : Object.values(draft.slots)).filter((m) => m.trim() !== ""))]
    .filter((m) => !hasCatalog || !catalog.data || known.has(m) || savedSlots.has(m) || m in draft.models);
  const payload = body(draft);
  const dirty = JSON.stringify(payload) !== saved;
  const parallelError = Number.isInteger(Number(draft.parallel)) && Number(draft.parallel) >= 1 && Number(draft.parallel) <= 8 ? null : "A whole number from 1 to 8.";
  const budgetError = Number(draft.budget) > 0 && Number(draft.budget) <= 100 ? null : "More than $0 and at most $100.";

  function switchProvider(id: string) {
    if (!view) return;
    const next = draftFor(view, id);
    setDraft({ ...next, parallel: draft!.parallel, budget: draft!.budget, skip: draft!.skip });
    setTest(null);
    setTestError(null);
  }

  function setModel(id: string, change: Partial<ModelForm[string]>) {
    setDraft((d) => {
      if (!d) return d;
      const old = d.models[id] ?? { context_length: "", input_per_m: "", output_per_m: "", json_mode: "auto" as JsonMode, vision: "" as const };
      return { ...d, models: { ...d.models, [id]: { ...old, ...change } } };
    });
  }

  async function run<T>(name: string, action: () => Promise<T>): Promise<T | null> {
    setBusy(name);
    setError(null);
    try {
      return await action();
    } catch (cause) {
      setError(toApiError(cause));
      return null;
    } finally {
      setBusy(null);
    }
  }

  function applyView(next: AISettingsView, keepDraft: boolean) {
    setView(next);
    if (!keepDraft) {
      const d = draftFor(next, next.provider);
      setDraft(d);
      setSaved(JSON.stringify(body(d)));
    }
  }

  async function save(): Promise<boolean> {
    const next = await run("save", () => put<AISettingsView>("/api/ai/settings", payload));
    if (next) { applyView(next, false); toast("AI settings saved"); }
    return next !== null;
  }

  async function saveKey() {
    const next = await run("key", () => put<AISettingsView>("/api/ai/key", { provider: draft!.provider, key }));
    if (next) { setKey(""); applyView(next, true); toast("API key saved in Windows Credential Manager"); }
  }

  async function removeKey() {
    const next = await run("remove", () => del<AISettingsView>(`/api/ai/key?provider=${draft!.provider}`));
    if (next) { applyView(next, true); toast("API key removed"); }
  }

  async function testConnection() {
    setTest(null);
    setTestError(null);
    if (dirty && !(await save())) return;
    setBusy("test");
    try {
      setTest(await post<AITestResult>("/api/ai/test", { slot: "scan" }));
    } catch (cause) {
      setTestError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const otherActive = view.provider !== draft.provider;

  return (
    <Card
      title="AI provider"
      description="Thread mode sends the post and its comment text (never usernames) to this provider."
      actions={<Button variant="primary" icon={<Save size={16} aria-hidden="true" />} busy={busy === "save"}
        disabled={!dirty || parallelError !== null || budgetError !== null || busy !== null} onClick={() => void save()}>Save AI settings</Button>}
    >
      <div className="flex flex-col gap-6">
        {error ? <ErrorBox error={error} /> : null}

        <div className="grid max-w-3xl gap-6 md:grid-cols-[220px_1fr]">
          <Field label="Provider">
            {(props) => (
              <select {...props} className={inputClass} value={draft.provider} onChange={(e) => switchProvider(e.target.value)}>
                {view.providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
            )}
          </Field>
          <Field label="Base URL" hint={draft.baseUrl !== provider.default_base_url ? `The preset is ${provider.default_base_url}` : "The OpenAI-compatible address of the provider."}>
            {(props) => <input {...props} className={cx(inputClass, "font-mono text-[13px]")} spellCheck={false} value={draft.baseUrl} onChange={(e) => set({ baseUrl: e.target.value })} />}
          </Field>
        </div>
        {otherActive ? <Notice>Save to switch thread mode to {provider.label}. Each provider keeps its own key, models and prices.</Notice> : null}

        <section aria-label="API key" className="flex max-w-3xl flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <span className="font-medium text-ink">API key</span>
            {provider.key.set ? <Badge tone="accent">Saved {provider.key.hint}</Badge> : <Badge>Not set</Badge>}
            <span className="text-muted">Stored in Windows Credential Manager, never in files.</span>
          </div>
          {provider.key.error ? <ErrorBox message={provider.key.error} /> : null}
          <div className="flex flex-wrap gap-2">
            <label htmlFor="ai-key" className="sr-only">New API key for {provider.label}</label>
            <input id="ai-key" type="password" autoComplete="off" spellCheck={false} className={cx(inputClass, "min-w-[260px] flex-1 font-mono text-[13px]")}
              placeholder={provider.key.set ? "Paste a new key to replace the saved one" : "Paste your API key"} value={key} onChange={(e) => setKey(e.target.value)} />
            <Button icon={<KeyRound size={15} aria-hidden="true" />} busy={busy === "key"} disabled={key.trim() === "" || busy !== null} onClick={() => void saveKey()}>Save key</Button>
            {provider.key.set ? <Button variant="ghost" icon={<Trash2 size={15} aria-hidden="true" />} busy={busy === "remove"} disabled={busy !== null} onClick={() => void removeKey()}>Remove</Button> : null}
          </div>
          <p className="text-[13px] text-muted">{provider.key_help}</p>
        </section>

        <section aria-label="Models" className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-[13px] font-semibold text-ink">Models</h3>
            {hasCatalog ? (
              <span className="flex items-center gap-2 text-[12px] text-muted">
                {catalog.loading ? "Loading the OpenRouter model list" : catalog.data ? `${num(catalog.data.models.length)} OpenRouter models${catalog.data.fetched_at ? `, list from ${day(catalog.data.fetched_at)}` : " (saved list)"}` : ""}
                <Button size="sm" variant="ghost" icon={<RefreshCw size={14} aria-hidden="true" />} disabled={catalog.loading} onClick={() => setCatalogTick((t) => t + 1)}>Refresh list</Button>
              </span>
            ) : null}
          </div>
          {catalog.error ? <ErrorBox error={catalog.error} onRetry={catalog.reload} /> : null}
          <label className="flex cursor-pointer items-center gap-2 text-sm text-ink">
            <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={draft.oneModel}
              onChange={(e) => set({ oneModel: e.target.checked, slots: e.target.checked ? { ...draft.slots, label: "", synthesize: "" } : { ...draft.slots, label: draft.slots.label || draft.slots.scan, synthesize: draft.slots.synthesize || draft.slots.scan } })} />
            Use one model for scan, label and synthesize
          </label>
          <div className="grid max-w-3xl gap-4">
            {(draft.oneModel ? (["scan"] as AISlot[]) : (["scan", "label", "synthesize"] as AISlot[])).map((slot) => (
              <ModelPicker key={slot} id={`slot-${slot}`} label={draft.oneModel ? "Model" : `${SLOT_LABEL[slot]} model`}
                hint={draft.oneModel ? "Reads the post and comments, labels each comment and writes the report." : undefined}
                value={draft.slots[slot]} onChange={(v) => setSlot(slot, v)} catalog={hasCatalog ? catalog.data?.models ?? [] : null} />
            ))}
            <ModelPicker id="slot-vision" label="Vision model (optional)" visionOnly
              hint="Only for posts with images: it describes each image once, so text-only models can use it. Leave empty to ignore images."
              value={draft.slots.vision} onChange={(v) => setSlot("vision", v)} catalog={hasCatalog ? catalog.data?.models ?? [] : null} />
          </div>
          {usedModels.length > 0 ? (
            <div className="overflow-x-auto rounded-md border border-line">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-line text-left text-[12px] uppercase tracking-wide text-faint">
                    <th scope="col" className="px-3 py-2 font-medium">Model</th>
                    <th scope="col" className="px-3 py-2 font-medium">Context (tokens)</th>
                    <th scope="col" className="px-3 py-2 font-medium">Input $ / M</th>
                    <th scope="col" className="px-3 py-2 font-medium">Output $ / M</th>
                    <th scope="col" className="px-3 py-2 font-medium">Structured output</th>
                    <th scope="col" className="px-3 py-2 font-medium">Images</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {usedModels.map((id) => {
                    const m = draft.models[id] ?? { context_length: "", input_per_m: "", output_per_m: "", json_mode: "auto" as JsonMode, vision: "" as const };
                    const c = known.get(id);
                    const missingPrice = (m.input_per_m === "" && c?.input_per_m == null) || (m.output_per_m === "" && c?.output_per_m == null);
                    return (
                      <tr key={id}>
                        <td className="max-w-[240px] px-3 py-2 align-top">
                          <div className="break-all font-mono text-[12px] text-ink">{id}</div>
                          {missingPrice ? <div className="mt-1 text-[12px] text-warn">Enter prices so costs can be estimated.</div> : null}
                        </td>
                        <td className="px-3 py-2 align-top"><NumberCell label={`Context length of ${id}`} value={m.context_length} placeholder={c?.context_length != null ? String(c.context_length) : "e.g. 64000"} onChange={(v) => setModel(id, { context_length: v })} /></td>
                        <td className="px-3 py-2 align-top"><NumberCell label={`Input price of ${id}`} value={m.input_per_m} placeholder={c?.input_per_m != null ? String(c.input_per_m) : "e.g. 0.27"} onChange={(v) => setModel(id, { input_per_m: v })} /></td>
                        <td className="px-3 py-2 align-top"><NumberCell label={`Output price of ${id}`} value={m.output_per_m} placeholder={c?.output_per_m != null ? String(c.output_per_m) : "e.g. 1.10"} onChange={(v) => setModel(id, { output_per_m: v })} /></td>
                        <td className="px-3 py-2 align-top">
                          <select aria-label={`Structured output for ${id}`} className={cx(inputClass, "h-8 w-36 text-[13px]")} value={m.json_mode} onChange={(e) => setModel(id, { json_mode: e.target.value as JsonMode })}>
                            {(Object.keys(MODE_LABEL) as JsonMode[]).map((k) => <option key={k} value={k}>{MODE_LABEL[k]}</option>)}
                          </select>
                        </td>
                        <td className="px-3 py-2 align-top">
                          <select aria-label={`Does ${id} accept images`} className={cx(inputClass, "h-8 min-w-[6rem] text-[13px]")} value={m.vision} onChange={(e) => setModel(id, { vision: e.target.value as "" | "yes" | "no" })}>
                            <option value="">{c?.vision != null ? (c.vision ? "Yes" : "No") : "Unknown"}</option>
                            <option value="yes">Yes</option>
                            <option value="no">No</option>
                          </select>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              <p className="border-t border-line px-3 py-2 text-[12px] text-muted">
                Prices are US dollars per million tokens.{hasCatalog ? " Empty fields use the OpenRouter list (shown in grey)." : " Copy them from the provider's price page."} "Automatic" structured output tries JSON schema, then JSON mode, then a plain prompt.
              </p>
            </div>
          ) : null}
        </section>

        <section aria-label="Test connection" className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <Button icon={<PlugZap size={16} aria-hidden="true" />} busy={busy === "test"} disabled={busy !== null || !draft.slots.scan} onClick={() => void testConnection()}>Test connection</Button>
            <span className="text-[13px] text-muted">{dirty ? "Saves your changes, then sends one tiny request." : "Sends one tiny request to the model above (costs a fraction of a cent)."}</span>
          </div>
          {test ? (
            <div role="status" className="rounded-md border border-line bg-sunken px-4 py-3 text-sm" data-testid="ai-test-result">
              <div className="font-medium text-ink">{test.provider} answered in {test.seconds} s: <span className="font-mono">{test.reply ? `"${test.reply}"` : "(empty)"}</span></div>
              <div className="mt-1 text-[13px] text-muted">
                Model {test.model}. {num(test.usage.input_tokens)} input and {num(test.usage.output_tokens)} output tokens{test.usage.estimated ? " (estimated)" : ""}, cost {money(test.usage.usd)}.
              </div>
              {test.note ? <div className="mt-1 text-[13px] text-warn">{test.note}</div> : null}
            </div>
          ) : null}
          {testError ? <ErrorBox error={testError} /> : null}
        </section>

        <section aria-label="Analysis defaults" className="grid max-w-3xl gap-6 md:grid-cols-3">
          <Field label="Parallel batches" hint="How many requests run at once. 2 is safe for most accounts." error={parallelError}>
            {(props) => <input {...props} type="number" min={1} max={8} step={1} inputMode="numeric" className={inputClass} value={draft.parallel} onChange={(e) => set({ parallel: e.target.value })} />}
          </Field>
          <Field label="Default budget cap (US $)" hint="An analysis pauses when its cost reaches this. You can raise it per run." error={budgetError}>
            {(props) => <input {...props} type="number" min={0.01} max={100} step={0.05} inputMode="decimal" className={inputClass} value={draft.budget} onChange={(e) => set({ budget: e.target.value })} />}
          </Field>
          <div className="flex flex-col gap-1.5">
            <span className="text-[13px] font-medium text-ink">Low-value comments</span>
            <label className="flex cursor-pointer items-start gap-2 text-sm text-ink">
              <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={draft.skip} onChange={(e) => set({ skip: e.target.checked })} />
              <span>Skip them <span className="block text-[13px] text-muted">Under 6 words, no replies, score 1 or less, or bots. The report says how many were skipped.</span></span>
            </label>
          </div>
        </section>
      </div>
    </Card>
  );
}

function NumberCell({ label, value, placeholder, onChange }: { label: string; value: string; placeholder: string; onChange: (v: string) => void }) {
  return <input aria-label={label} type="number" min={0} step="any" inputMode="decimal" className={cx(inputClass, "h-8 w-24 text-[13px]")} value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />;
}

/** A model id box. With a catalog (OpenRouter) it searches the list as you type. */
function ModelPicker({ id, label, hint, value, onChange, catalog, visionOnly = false }: {
  id: string; label: string; hint?: string; value: string; onChange: (v: string) => void; catalog: AIModelInfo[] | null; visionOnly?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const matches = useMemo(() => {
    if (!catalog) return [];
    const words = value.toLowerCase().split(/\s+/).filter(Boolean);
    return catalog
      .filter((m) => (!visionOnly || m.vision) && words.every((w) => m.id.toLowerCase().includes(w) || m.name.toLowerCase().includes(w)))
      .slice(0, 40);
  }, [catalog, value, visionOnly]);
  const chosen = catalog?.find((m) => m.id === value) ?? null;
  return (
    <div className="relative flex flex-col gap-1.5">
      <label htmlFor={id} className="text-[13px] font-medium text-ink">{label}</label>
      <input
        id={id} className={cx(inputClass, "font-mono text-[13px]")} spellCheck={false} autoComplete="off" value={value}
        placeholder={catalog ? "Search or type a model id, e.g. deepseek" : "Model id, e.g. deepseek-chat"}
        role={catalog ? "combobox" : undefined} aria-expanded={catalog ? open : undefined} aria-controls={catalog ? `${id}-list` : undefined}
        onFocus={() => setOpen(true)} onBlur={() => window.setTimeout(() => setOpen(false), 150)}
        onChange={(e) => { onChange(e.target.value); setOpen(true); }}
        onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }}
      />
      {chosen ? (
        <p className="text-[12px] text-muted">
          {num(chosen.context_length)} tokens context, {money(chosen.input_per_m)} in / {money(chosen.output_per_m)} out per million
          {chosen.vision ? ", accepts images" : ""}{chosen.json_schema ? ", JSON schema" : chosen.json_object ? ", JSON mode" : ""}
        </p>
      ) : hint ? <p className="text-[13px] text-muted">{hint}</p> : null}
      {catalog && open && matches.length > 0 && !chosen ? (
        <ul id={`${id}-list`} role="listbox" className="absolute left-0 right-0 top-[64px] z-20 max-h-72 overflow-y-auto rounded-md border border-line-strong bg-surface py-1 shadow-sm">
          {matches.map((m) => (
            <li key={m.id} role="option" aria-selected={false}>
              <button type="button" className="flex w-full items-baseline justify-between gap-3 px-3 py-1.5 text-left hover:bg-sunken"
                onMouseDown={(e) => e.preventDefault()} onClick={() => { onChange(m.id); setOpen(false); }}>
                <span className="min-w-0 truncate font-mono text-[12px] text-ink">{m.id}</span>
                <span className="shrink-0 text-[12px] tabular-nums text-muted">
                  {m.context_length ? `${Math.round(m.context_length / 1000)}k` : "?"} · {money(m.input_per_m)} / {money(m.output_per_m)}{m.vision ? " · images" : ""}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
