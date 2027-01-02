import { describe, expect, test } from "vitest";

import { formatTimestamp } from "@/lib/format";
import { elapsedLabel } from "@/pages/import/importStatus";
import {
  clockSeconds,
  lineTime,
  clockTime,
  elapsed,
  formatElapsed,
  startedLabel,
} from "@/pages/settings/activity/activityTime";

describe("startedLabel", () => {
  // Local times, so the calendar day is this browser's, whatever its zone.
  const now = new Date(2027, 0, 2, 1, 0);

  test.each<[string, Date, string]>([
    ["earlier today", new Date(2027, 0, 2, 0, 5), "Today"],
    // Two hours ago, but on the calendar day before.
    ["late last night", new Date(2027, 0, 1, 23, 0), "Yesterday"],
  ])("%s reads %s and the clock", (_, at, day) => {
    const iso = at.toISOString();
    expect(startedLabel(iso, now)).toBe(`${day} ${clockTime(iso)}`);
  });

  test("two days back and older, the date and the clock", () => {
    const iso = new Date(2026, 11, 31, 14, 2).toISOString();
    expect(startedLabel(iso, now)).toBe(formatTimestamp(iso));
  });
});

test("clockTime is the browser's hour and minute, not the wire's", () => {
  const at = new Date(2027, 0, 1, 14, 2);
  expect(clockTime(at.toISOString())).toBe(
    at.toLocaleTimeString(undefined, { timeStyle: "short" }),
  );
});

test("clockSeconds adds the second", () => {
  const at = new Date(2027, 0, 1, 14, 2, 7);
  expect(clockSeconds(at.toISOString())).toBe(
    at.toLocaleTimeString(undefined, { timeStyle: "medium" }),
  );
});

test("lineTime is the time alone today, and the day with it on any other day", () => {
  const now = new Date(2027, 0, 2, 9, 0);
  const today = new Date(2027, 0, 2, 8, 2, 7).toISOString();
  // Less than a day back, and still another day.
  const before = new Date(2027, 0, 1, 23, 59, 58);
  expect(lineTime(today, now)).toBe(clockSeconds(today));
  expect(lineTime(before.toISOString(), now)).toBe(
    before.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      second: "2-digit",
    }),
  );
  expect(lineTime(before.toISOString(), now)).not.toBe(
    clockSeconds(before.toISOString()),
  );
});

describe("formatElapsed", () => {
  test.each([
    [0, "1s"], // shorter than a second still took some time
    [48, "48s"],
    [60, "1m"],
    // The inner space does not break, as on the import page.
    [192, "3m\u00a012s"],
    [3_600, "1h"],
    [3_900, "1h\u00a05m"],
    [90_000, "25h"],
  ])("%i seconds reads %s", (seconds, words) => {
    expect(formatElapsed(seconds)).toBe(words);
  });
});

test("elapsed is the time between two wire timestamps", () => {
  expect(elapsed("2027-01-01T14:02:00.400Z", "2027-01-01T14:05:12.600Z")).toBe(
    "3m\u00a012s",
  );
});

test("a length reads here as it does while the import runs", () => {
  for (const seconds of [48.9, 192.9, 3_900]) {
    expect(formatElapsed(seconds)).toBe(elapsedLabel(seconds));
  }
});
