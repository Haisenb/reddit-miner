// Highlight matched signal phrases (and search words) inside plain text, without innerHTML.

import type { ReactNode } from "react";

function escapeRegex(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Build one case-insensitive pattern for all phrases; apostrophes and spacing are flexible. */
export function phrasePattern(phrases: string[]): RegExp | null {
  const parts = [...new Set(phrases.map((p) => p.trim().toLowerCase()).filter(Boolean))]
    .sort((a, b) => b.length - a.length)
    .map((phrase) =>
      phrase.split(/\s+/).map((word) => escapeRegex(word).replace(/['’]/g, "['’]")).join("\\s+"));
  if (parts.length === 0) return null;
  return new RegExp(`(?<![\\p{L}\\p{N}_])(?:${parts.join("|")})(?![\\p{L}\\p{N}_])`, "giu");
}

export function Highlighted({ text, pattern }: { text: string; pattern: RegExp | null }): ReactNode {
  if (!pattern || text === "") return text;
  const out: ReactNode[] = [];
  let last = 0;
  pattern.lastIndex = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index ?? 0;
    if (match[0] === "") continue;
    if (start > last) out.push(text.slice(last, start));
    out.push(<mark key={start}>{match[0]}</mark>);
    last = start + match[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
