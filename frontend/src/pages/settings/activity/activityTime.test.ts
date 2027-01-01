import { describe, expect, test } from "vitest";

import { formatTimestamp } from "@/lib/format";
import {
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

describe("formatElapsed", () => {
  test.each([
    [0, "1 s"], // shorter than a second still took some time
    [48, "48 s"],
    [60, "1 min"],
    [192, "3 min 12 s"],
    [3_600, "1 h"],
    [3_900, "1 h 5 min"],
    [90_000, "25 h"],
  ])("%i seconds reads %s", (seconds, words) => {
    expect(formatElapsed(seconds)).toBe(words);
  });
});

test("elapsed is the time between two wire timestamps", () => {
  expect(elapsed("2027-01-01T14:02:00.400Z", "2027-01-01T14:05:12.600Z")).toBe(
    "3 min 12 s",
  );
});
