// Date presets for a new run, and the request fields each one turns into.

export type PresetId = "7" | "15" | "30" | "90" | "custom";

export const PRESETS: { id: PresetId; label: string; days: number | null }[] = [
  { id: "7", label: "Last 7 days", days: 7 },
  { id: "15", label: "Last 15 days", days: 15 },
  { id: "30", label: "Last 30 days", days: 30 },
  { id: "90", label: "Last 90 days", days: 90 },
  { id: "custom", label: "Custom range", days: null },
];

const DAY_MS = 86_400_000;

export interface DateRange {
  since: Date;
  until: Date;
}

/** "Last N days" means the N x 24 hours ending now, exactly as the engine's --days N. */
export function presetToRange(days: number, now: Date = new Date()): DateRange {
  return { since: new Date(now.getTime() - days * DAY_MS), until: now };
}

/** A custom range covers whole UTC days: since 00:00 up to the end of the `until` day. */
export function customToRange(since: string, until: string, now: Date = new Date()): DateRange | null {
  if (!isIsoDate(since) || (until !== "" && !isIsoDate(until))) return null;
  const start = new Date(`${since}T00:00:00Z`);
  const end = until === "" ? now : new Date(new Date(`${until}T00:00:00Z`).getTime() + DAY_MS);
  const capped = end.getTime() > now.getTime() ? now : end;
  return start.getTime() < capped.getTime() ? { since: start, until: capped } : null;
}

export function isIsoDate(text: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return false;
  const parsed = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === text;
}

export function isoDate(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** The fields sent to the backend: a preset sends `days`, a custom range sends dates. */
export function rangeRequest(
  preset: PresetId,
  since: string,
  until: string,
): { days: number } | { since: string; until?: string } | null {
  const chosen = PRESETS.find((p) => p.id === preset);
  if (chosen && chosen.days !== null) return { days: chosen.days };
  if (customToRange(since, until) === null) return null;
  return until === "" ? { since } : { since, until };
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function formatDay(date: Date): string {
  return `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}`;
}

export function formatRange(range: DateRange): string {
  return `${formatDay(range.since)} to ${formatDay(range.until)} (UTC)`;
}
