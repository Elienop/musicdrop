import { describe, expect, test } from "vitest";

import {
  foldedLine,
  foldedName,
  outcomeWord,
  runTitle,
  statusNote,
  statusWords,
} from "@/pages/settings/activity/activityWords";

/**
 * Every status word the backend writes into the activity history, read from its
 * source on 2027-01-01. A word added there has to be added here by hand: the
 * wire types it as a plain string, so nothing else can notice. Until then the
 * page shows the raw word.
 */
const WRITTEN = {
  // backend/app/import_jobs/history.py `_RESULT` (imports, sweeps, the inbox
  // and review decisions). backend/app/bank/apply_runner.py writes two of them.
  import: [
    "imported",
    "imported_as_is",
    "skipped_by_you",
    "sent_to_review",
    "duplicate_waiting",
    "no_match",
    "no_match_source_down",
    "replace_refused",
    "did_not_land",
    "importing",
    "not_decided",
  ],
  // backend/app/lyrics_jobs/runner.py `_record_history` (`found` is written as
  // `synced` or `plain`).
  lyrics: ["synced", "plain", "instrumental", "not_found", "fetch_failed"],
  // backend/app/artist_art_jobs/runner.py `_record`.
  artist_art: ["written", "no_image", "not_retried", "source_failed", "failed"],
  // backend/app/reorganize_jobs/runner.py `_record_history` (and `failed`).
  reorganize: ["moved"],
  // backend/app/disk_sync_jobs/runner.py `_record_history`.
  disk_sync: ["removed", "updated", "read_error"],
  // backend/app/plex/sync.py `_record_tracks`, `_record_failed_account`.
  plex_sync: ["not_matched", "not_shared", "account_failed"],
  // backend/app/activity/recorder.py `_Run.connection`, for every job.
  connection: ["connection_failed"],
  // Every `run.count(...)`: totals that have no line of their own.
  tallies: [
    "already_imported",
    "skipped_existing",
    "skipped_checked",
    "skipped_instrumental",
    "skipped_no_metadata",
    "skipped",
    "unchanged",
    "matched",
  ],
};

/** What the page prints for a word it has no entry for. */
function raw(word: string): string {
  return word.replaceAll("_", " ");
}

describe("statusWords", () => {
  test.each(Object.values(WRITTEN).flat())("%s has words of its own", (word) => {
    const words = statusWords(word);
    expect(words).not.toBe("");
    // Every entry opens with a capital, so an entry is never the raw word.
    expect(words).not.toBe(raw(word));
    expect(words).toMatch(/^[A-Z][^_!]*$/);
  });

  test("a no-match while a source was down keeps its status short, and says why under it", () => {
    expect(statusWords("no_match_source_down")).toBe("No match");
    expect(statusNote("no_match_source_down")).toBe(
      "A metadata source failed during this import.",
    );
    expect(statusNote("no_match")).toBeNull();
    expect(statusNote("still_being_imported")).toBeNull();
  });

  test.each([
    ["connection_failed", "Request failed"],
    ["source_failed", "Source failed"],
    ["fetch_failed", "Lookup failed"],
    ["not_decided", "Not decided"],
  ])("%s reads %s", (word, shown) => {
    expect(statusWords(word)).toBe(shown);
  });

  test("an album still being filed is never called imported", () => {
    expect(statusWords("importing", { running: true })).toBe("Importing");
    expect(statusWords("importing", { running: false })).toBe("Not confirmed");
  });

  test.each([
    ["still_being_imported", "still being imported"],
    // Names an object inherits: a plain lookup would find a function.
    ["constructor", "constructor"],
    ["toString", "toString"],
  ])("an unknown word %s shows as %s", (word, shown) => {
    expect(statusWords(word)).toBe(shown);
  });
});

describe("foldedLine", () => {
  test("says what was imported", () => {
    expect(foldedLine({ imported: 12 })).toBe("12 albums imported");
    expect(foldedLine({ imported: 1 })).toBe("1 album imported");
  });

  test("joins the successes, then the plain counts", () => {
    expect(
      foldedLine({ not_found: 6, plain: 9, skipped_existing: 4012, synced: 31 }),
    ).toBe("31 synced · 9 plain · 6 not found · 4,012 had lyrics".replaceAll(" · ", " ·\u00a0"));
  });

  test("leaves out what is listed as a problem, and a zero", () => {
    expect(
      foldedLine({
        already_imported: 4,
        connection_failed: 1,
        imported: 1,
        no_match_source_down: 1,
        imported_as_is: 0,
      }),
    ).toBe("1 album imported ·\u00a04 already imported");
  });

  test("every problem word stays off the line", () => {
    const problems = [
      "sent_to_review",
      "duplicate_waiting",
      "no_match",
      "no_match_source_down",
      "replace_refused",
      "did_not_land",
      "fetch_failed",
      "source_failed",
      "failed",
      "read_error",
      "not_matched",
      "not_shared",
      "account_failed",
      "connection_failed",
      "not_decided",
    ];
    for (const word of problems) expect(foldedLine({ [word]: 3 })).toBe("");
  });

  test("counts an album the job never confirmed apart from the imported ones", () => {
    const counts = { importing: 1, imported: 12 };
    expect(foldedLine(counts)).toBe(
      "12 albums imported ·\u00a01 album not confirmed",
    );
    expect(foldedLine({ importing: 3 })).toBe("3 albums not confirmed");
    expect(foldedLine(counts, new Set(), { running: true })).toBe(
      "12 albums imported ·\u00a01 importing",
    );
    expect(foldedName(counts)).toBe(
      "12 imported albums, 1 album not confirmed",
    );
  });

  test("an unknown word is counted raw, unless the run lists it as a problem", () => {
    const counts = { imported: 1, never_answered: 2, still_importing: 1 };
    expect(foldedLine(counts, new Set(["never_answered"]))).toBe(
      "1 album imported ·\u00a01 still importing",
    );
  });
});

describe("foldedName", () => {
  test.each([
    [{ imported: 12 }, "12 imported albums"],
    [{ imported: 1 }, "1 imported album"],
    // The counted-only totals have no lines to show.
    [{ synced: 31, plain: 9, skipped_existing: 4012 }, "31 synced, 9 plain"],
  ])("%o opens %s", (counts, name) => {
    expect(foldedName(counts)).toBe(name);
  });

  test("nothing to open when every total is only counted", () => {
    expect(foldedName({ unchanged: 4012, connection_failed: 1 })).toBe("");
  });
});

test.each([
  ["import", "Import"],
  ["sweep", "Sweep & bank"],
  ["inbox", "Inbox"],
  ["review", "Review"],
  ["lyrics", "Lyrics"],
  ["artist_art", "Artist art"],
  ["reorganize", "Reorganize"],
  ["disk_sync", "Disk sync"],
  ["plex_sync", "Plex sync"],
  ["connection", "Connection"],
  ["tag_rewrite", "tag rewrite"],
])("runTitle(%s) is %s", (kind, title) => {
  expect(runTitle(kind)).toBe(title);
});

test.each([
  ["done", null],
  ["running", "Running"],
  ["failed", "Failed"],
  ["stopped", "Stopped"],
  ["interrupted", "Interrupted"],
  ["timed_out", "timed out"],
])("outcomeWord(%s) is %s", (outcome, word) => {
  expect(outcomeWord(outcome)).toBe(word);
});
