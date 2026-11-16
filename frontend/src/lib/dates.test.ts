import { describe, expect, it } from "vitest";
import { customToRange, formatRange, isIsoDate, presetToRange, PRESETS, rangeRequest } from "./dates";

const NOW = new Date("2026-11-16T13:20:00Z");

describe("date presets", () => {
  it("offers 7, 15, 30, 90 days and a custom range", () => {
    expect(PRESETS.map((p) => p.label)).toEqual([
      "Last 7 days", "Last 15 days", "Last 30 days", "Last 90 days", "Custom range",
    ]);
  });

  it("turns a preset into the N x 24 hours ending now", () => {
    const range = presetToRange(15, NOW);
    expect(range.until.toISOString()).toBe("2026-11-16T13:20:00.000Z");
    expect(range.since.toISOString()).toBe("2026-11-01T13:20:00.000Z");
    expect(range.until.getTime() - range.since.getTime()).toBe(15 * 86_400_000);
    expect(formatRange(presetToRange(30, NOW))).toBe("17 Oct 2026 to 16 Nov 2026 (UTC)");
    expect(presetToRange(7, NOW).since.toISOString()).toBe("2026-11-09T13:20:00.000Z");
    expect(presetToRange(90, NOW).since.toISOString()).toBe("2026-08-18T13:20:00.000Z");
  });

  it("sends `days` for presets and dates for a custom range", () => {
    expect(rangeRequest("7", "", "")).toEqual({ days: 7 });
    expect(rangeRequest("15", "2026-01-01", "2026-01-05")).toEqual({ days: 15 });
    expect(rangeRequest("90", "", "")).toEqual({ days: 90 });
    expect(rangeRequest("custom", "2026-10-10", "2026-10-12")).toEqual({
      since: "2026-10-10", until: "2026-10-12",
    });
    expect(rangeRequest("custom", "2026-10-10", "")).toEqual({ since: "2026-10-10" });
    expect(rangeRequest("custom", "", "")).toBeNull();
    expect(rangeRequest("custom", "2026-10-12", "2026-10-10")).toBeNull();
  });

  it("treats a custom range as whole UTC days, capped at now", () => {
    const range = customToRange("2026-10-10", "2026-10-12", NOW);
    expect(range?.since.toISOString()).toBe("2026-10-10T00:00:00.000Z");
    expect(range?.until.toISOString()).toBe("2026-10-13T00:00:00.000Z");
    expect(customToRange("2026-11-10", "2026-12-31", NOW)?.until).toEqual(NOW);
    expect(customToRange("2026-11-10", "", NOW)?.until).toEqual(NOW);
    expect(customToRange("2026-12-01", "", NOW)).toBeNull();
  });

  it("validates dates", () => {
    expect(isIsoDate("2026-10-10")).toBe(true);
    expect(isIsoDate("2026-02-30")).toBe(false);
    expect(isIsoDate("10-10-2026")).toBe(false);
  });
});
