// Screen 6: rate limit, data folder, language, the author-hash salt, and the AI provider.

import { useEffect, useState } from "react";
import { Eye, EyeOff, RefreshCw, Save } from "lucide-react";
import { post, put, get, toApiError, type ApiError, type SettingsData } from "../api";
import { Button, Card, ConfirmDialog, ErrorBox, Field, inputClass, Loading, Notice, Page, useLoad, useToast } from "../ui";
import { AIProviderSettings } from "./SettingsAI";

const LANGUAGE: Record<string, string> = { en: "English", nl: "Dutch (Nederlands)" };

export function SettingsScreen() {
  const toast = useToast();
  const settings = useLoad(() => get<SettingsData>("/api/settings"), "settings");
  const [rate, setRate] = useState("");
  const [language, setLanguage] = useState("en");
  const [folder, setFolder] = useState("");
  const [showSalt, setShowSalt] = useState(false);
  const [confirmSalt, setConfirmSalt] = useState(false);
  const [busy, setBusy] = useState<"save" | "salt" | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [restart, setRestart] = useState(false);
  const [current, setCurrent] = useState<SettingsData | null>(null);

  useEffect(() => { if (settings.data) apply(settings.data); }, [settings.data]);

  function apply(data: SettingsData) {
    setCurrent(data);
    setRate(String(data.rate_limit_per_sec));
    setLanguage(data.language);
    setFolder(data.next_data_folder);
  }

  const rateValue = Number(rate);
  const rateError = rate !== "" && rateValue > 0 && rateValue <= 20 ? null : "Enter a number above 0 and at most 20.";
  const dirty = current !== null && (rateValue !== current.rate_limit_per_sec || language !== current.language || folder.trim() !== current.next_data_folder);

  async function save() {
    if (!current || rateError) return;
    setBusy("save");
    setError(null);
    try {
      const body: Record<string, unknown> = { rate_limit_per_sec: rateValue, language };
      if (folder.trim() !== current.next_data_folder) body.data_folder = folder.trim();
      const reply = await put<SettingsData>("/api/settings", body);
      apply(reply);
      setRestart(reply.restart_required === true || reply.next_data_folder !== reply.data_folder);
      toast("Settings saved");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  async function newSalt() {
    setBusy("salt");
    setError(null);
    try {
      apply(await post<SettingsData>("/api/settings/regenerate-salt"));
      toast("A new salt was generated");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
      setConfirmSalt(false);
    }
  }

  return (
    <Page
      title="Settings"
      subtitle="These settings are stored in config.yaml inside the data folder."
      actions={<Button variant="primary" icon={<Save size={16} aria-hidden="true" />} busy={busy === "save"} disabled={!dirty || rateError !== null || busy !== null} onClick={() => void save()}>Save settings</Button>}
    >
      {settings.error ? <ErrorBox error={settings.error} onRetry={settings.reload} /> : null}
      {error ? <ErrorBox error={error} /> : null}
      {settings.loading && !current ? <Card><Loading label="Loading settings" lines={4} /></Card> : null}

      {current ? (
        <>
          {restart || current.next_data_folder !== current.data_folder ? (
            <Notice tone="warn" title="Restart reddit-miner to use the new data folder">
              Until you restart, the program keeps working in {current.data_folder}. Existing data is not moved to the new folder.
            </Notice>
          ) : null}

          <Card title="Downloading">
            <div className="grid max-w-2xl gap-6 md:grid-cols-2">
              <Field label="Requests per second" hint="How fast the archive is asked for data. 1 is polite and the default." error={rateError}>
                {(props) => <input {...props} type="number" min={0.1} max={20} step={0.1} inputMode="decimal" className={inputClass} value={rate} onChange={(e) => setRate(e.target.value)} />}
              </Field>
              <Field label="Language" hint="Which phrase lists are used when threads are built.">
                {(props) => (
                  <select {...props} className={inputClass} value={language} onChange={(e) => setLanguage(e.target.value)}>
                    {current.languages.map((l) => <option key={l} value={l}>{LANGUAGE[l] ?? l}</option>)}
                  </select>
                )}
              </Field>
            </div>
          </Card>

          <AIProviderSettings />

          <Card title="Data folder" description="Where the database, settings and exports are kept.">
            <Field label="Folder" hint="Give a full path. A change takes effect after a restart; existing data stays where it is." className="max-w-2xl">
              {(props) => <input {...props} className={`${inputClass} font-mono text-[13px]`} spellCheck={false} value={folder} onChange={(e) => setFolder(e.target.value)} />}
            </Field>
          </Card>

          <Card title="Author-hash salt" description="Author names are never stored. Each author becomes a short hash made with this secret value.">
            <div className="flex flex-col gap-4">
              <div className="flex max-w-2xl flex-col gap-1.5">
                <label htmlFor="salt-value" className="text-[13px] font-medium text-ink">Salt</label>
                <div className="flex gap-2">
                  <input id="salt-value" readOnly className={`${inputClass} font-mono text-[13px]`} type={showSalt ? "text" : "password"} value={current.salt} aria-describedby="salt-note" />
                  <Button icon={showSalt ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />} aria-pressed={showSalt} onClick={() => setShowSalt((v) => !v)}>
                    {showSalt ? "Hide" : "View"}
                  </Button>
                </div>
                <p id="salt-note" className="text-[13px] text-muted">Keep it private: with the salt, someone could check whether a known username is in your data.</p>
              </div>
              <div>
                <Button variant="danger" icon={<RefreshCw size={15} aria-hidden="true" />} onClick={() => setConfirmSalt(true)}>Regenerate salt</Button>
              </div>
            </div>
          </Card>

          <p className="text-[12px] text-faint">reddit-miner {current.version}. Served on this computer only (127.0.0.1).</p>
        </>
      ) : null}

      <ConfirmDialog
        open={confirmSalt} title="Regenerate the salt?" confirmLabel="Regenerate salt" danger busy={busy === "salt"}
        onConfirm={() => void newSalt()} onCancel={() => setConfirmSalt(false)}
      >
        <p>From now on the same author gets a different hash than before. In projects you already downloaded, new downloads will no longer match old ones, so counts such as OP replies become unreliable until you download those projects again.</p>
        <p className="mt-2">This cannot be undone.</p>
      </ConfirmDialog>
    </Page>
  );
}
