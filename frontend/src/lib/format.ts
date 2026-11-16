// Small display helpers. Nothing here ever returns "undefined", "null" or "false".

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function num(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("en-US") : "0";
}

export function day(ts: number | null | undefined): string {
  if (typeof ts !== "number") return "not yet";
  const d = new Date(ts * 1000);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
}

export function dayTime(ts: number | null | undefined): string {
  if (typeof ts !== "number") return "not yet";
  const d = new Date(ts * 1000);
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${day(ts)}, ${hh}:${mm} UTC`;
}

export function clock(ts: number): string {
  const d = new Date(ts * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
}

export function duration(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "unknown";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} sec`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} hours`;
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function pct(part: number, whole: number): string {
  return whole > 0 ? `${((100 * part) / whole).toFixed(1)}%` : "0%";
}

const SIGNAL_LABELS: Record<string, string> = {
  complaint: "Complaint",
  wish: "Wish",
  workaround: "Workaround",
  willingness_to_pay: "Willingness to pay",
  emotional_trigger: "Emotional trigger",
  switching_intent: "Switching intent",
  noise_filter: "Noise filter",
  promo_suspect: "Promo suspect",
};

export function signalLabel(key: string): string {
  return SIGNAL_LABELS[key] ?? key.replace(/_/g, " ");
}

const REMOVER_LABELS: Record<string, string> = {
  moderator: "by moderators",
  automod_filtered: "by the subreddit's automod filter",
  reddit: "by Reddit (spam or policy)",
  deleted: "by the author",
  author: "by the author",
  copyright_takedown: "copyright takedown",
  content_takedown: "content takedown",
  anti_evil_ops: "by Reddit's safety team",
  community_ops: "by Reddit's community team",
  legal_operations: "for legal reasons",
};

export function removerLabel(key: string): string {
  return REMOVER_LABELS[key] ?? key.replace(/_/g, " ");
}
