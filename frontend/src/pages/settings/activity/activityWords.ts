import { plural, SEGMENT_SEP } from "@/lib/format";

/**
 * The history's stored words, in the words the page shows.
 *
 * The wire types a status as a plain string, and a newer server can send a run
 * kind or an outcome this version has never heard of. So every lookup here falls
 * back to the stored word itself, and none of them throws or comes back blank.
 */

interface StatusEntry {
  /** What one line says. */
  words: string;
  /** `ok`: listed when the job's successes are opened. `tally`: a total with no
   * lines behind it. `problem`: already open above the folded line. */
  group: "ok" | "tally" | "problem";
  /** The words after the number on the folded line ("31 synced"). */
  counted?: (n: number) => string;
  /** The words after the number in the Show button's name, when they differ. */
  named?: (n: number) => string;
}

/** In the order the folded line lists them. */
const STATUS: ReadonlyMap<string, StatusEntry> = new Map<string, StatusEntry>([
  // Imports
  [
    "imported",
    {
      words: "Imported",
      group: "ok",
      counted: (n) => `${plural(n, "album")} imported`,
      named: (n) => `imported ${plural(n, "album")}`,
    },
  ],
  [
    "imported_as_is",
    { words: "Imported as is", group: "ok", counted: () => "imported as is" },
  ],
  [
    "skipped_by_you",
    { words: "Skipped by you", group: "ok", counted: () => "skipped by you" },
  ],
  ["sent_to_review", { words: "Sent to review", group: "problem" }],
  ["duplicate_waiting", { words: "Duplicate to review", group: "problem" }],
  ["no_match", { words: "No match", group: "problem" }],
  [
    "no_match_source_down",
    {
      words: "No match (a metadata source did not answer during this import)",
      group: "problem",
    },
  ],
  ["replace_refused", { words: "Not replaced", group: "problem" }],
  ["did_not_land", { words: "Not added", group: "problem" }],
  // Lyrics
  ["synced", { words: "Synced lyrics", group: "ok", counted: () => "synced" }],
  ["plain", { words: "Plain lyrics", group: "ok", counted: () => "plain" }],
  [
    "instrumental",
    { words: "Instrumental", group: "ok", counted: () => "instrumental" },
  ],
  ["not_found", { words: "Not found", group: "ok", counted: () => "not found" }],
  ["fetch_failed", { words: "Could not check", group: "problem" }],
  // Artist art
  ["written", { words: "Art saved", group: "ok", counted: () => "saved" }],
  [
    "no_image",
    { words: "No image found", group: "ok", counted: () => "without an image" },
  ],
  [
    "not_retried",
    {
      words: "Checked recently, not retried",
      group: "ok",
      counted: () => "checked recently",
    },
  ],
  ["source_failed", { words: "Source did not answer", group: "problem" }],
  // Reorganize, and an artist's art that could not all be written
  ["moved", { words: "Moved", group: "ok", counted: () => "moved" }],
  ["failed", { words: "Failed", group: "problem" }],
  // Disk sync
  ["removed", { words: "Removed", group: "ok", counted: () => "removed" }],
  ["updated", { words: "Updated", group: "ok", counted: () => "updated" }],
  ["read_error", { words: "Could not read", group: "problem" }],
  // Plex sync
  ["not_matched", { words: "Not found in Plex", group: "problem" }],
  ["not_shared", { words: "Not shared", group: "problem" }],
  ["account_failed", { words: "Sync failed", group: "problem" }],
  // Any job
  ["connection_failed", { words: "Did not answer", group: "problem" }],
  // Totals without lines
  [
    "already_imported",
    {
      words: "Already imported",
      group: "tally",
      counted: () => "already imported",
    },
  ],
  [
    "skipped_existing",
    { words: "Had lyrics", group: "tally", counted: () => "had lyrics" },
  ],
  [
    "skipped_checked",
    {
      words: "Checked before",
      group: "tally",
      counted: () => "checked before",
    },
  ],
  [
    "skipped_instrumental",
    {
      words: "Known instrumental",
      group: "tally",
      counted: () => "known instrumental",
    },
  ],
  [
    "skipped_no_metadata",
    { words: "No tags", group: "tally", counted: () => "without tags" },
  ],
  ["matched", { words: "Matched", group: "tally", counted: () => "matched" }],
  ["skipped", { words: "Skipped", group: "tally", counted: () => "skipped" }],
  [
    "unchanged",
    { words: "Unchanged", group: "tally", counted: () => "unchanged" },
  ],
]);

const RUN_TITLES: ReadonlyMap<string, string> = new Map([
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
]);

const OUTCOMES: ReadonlyMap<string, string> = new Map([
  ["running", "Running"],
  ["failed", "Failed"],
  ["stopped", "Stopped"],
  ["interrupted", "Interrupted"],
]);

/** What a job's lines are about, for "Show more albums". */
const LINE_NOUNS: ReadonlyMap<string, string> = new Map([
  ["import", "albums"],
  ["sweep", "albums"],
  ["inbox", "albums"],
  ["review", "albums"],
  ["lyrics", "tracks"],
  ["disk_sync", "tracks"],
  ["plex_sync", "tracks"],
  ["artist_art", "artists"],
]);

/** A stored word this version has no entry for: itself, readable. */
function rawWord(word: string): string {
  return word.replaceAll("_", " ");
}

/** "4,012", as the app's other sentences print a count. */
export function countText(n: number): string {
  return n.toLocaleString("en-US");
}

export function runTitle(kind: string): string {
  return RUN_TITLES.get(kind) ?? rawWord(kind);
}

export function statusWords(status: string): string {
  return STATUS.get(status)?.words ?? rawWord(status);
}

/** How a job ended, or null for the ordinary way, which needs no word. */
export function outcomeWord(outcome: string): string | null {
  return outcome === "done" ? null : (OUTCOMES.get(outcome) ?? rawWord(outcome));
}

/** What started a job, or null when the owner did. */
export function triggerWord(trigger: string): string | null {
  if (trigger === "manual") return null;
  return trigger === "automatic" ? "Automatic" : rawWord(trigger);
}

export function lineNoun(kind: string): string {
  return LINE_NOUNS.get(kind) ?? "lines";
}

/** "MusicBrainz did not answer". */
export function connectionWords(service: string, status: string): string {
  return status === "connection_failed"
    ? `${service} did not answer`
    : `${service}${SEGMENT_SEP}${statusWords(status)}`;
}

type Counts = Readonly<Record<string, number>>;

const NO_PROBLEMS: ReadonlySet<string> = new Set();

/** The totals that are not open as problems: successes in the table's order,
 * then the words it does not know, then the tallies. */
function folded(counts: Counts, problems: ReadonlySet<string>) {
  const known = [...STATUS].filter(([, entry]) => entry.group !== "problem");
  const unknown = Object.keys(counts)
    .filter((word) => !STATUS.has(word) && !problems.has(word))
    .map((word): [string, StatusEntry] => [
      word,
      { words: rawWord(word), group: "ok" },
    ]);
  const of = (group: string) => known.filter(([, entry]) => entry.group === group);
  return [...of("ok"), ...unknown, ...of("tally")]
    .map(([word, entry]) => ({ n: counts[word] ?? 0, entry }))
    .filter(({ n }) => n > 0);
}

/**
 * A job's successes and plain totals in one line: "12 albums imported · 4,012
 * already imported", or "" when there are none.
 *
 * `counts` does not say which of its words are problems. For the words in the
 * table above, the table does; `problems` holds the words of the lines the job
 * lists as problems, which settles it for a word the table does not know.
 */
export function foldedLine(
  counts: Counts,
  problems: ReadonlySet<string> = NO_PROBLEMS,
): string {
  return folded(counts, problems)
    .map(({ n, entry }) => `${countText(n)} ${entry.counted?.(n) ?? entry.words}`)
    .join(SEGMENT_SEP);
}

/** What opening that line lists, for the button's name: "12 imported albums".
 * "" when every total on it is only counted, and there is nothing to open. */
export function foldedName(
  counts: Counts,
  problems: ReadonlySet<string> = NO_PROBLEMS,
): string {
  return folded(counts, problems)
    .filter(({ entry }) => entry.group === "ok")
    .map(({ n, entry }) => {
      const words = entry.named?.(n) ?? entry.counted?.(n) ?? entry.words;
      return `${countText(n)} ${words}`;
    })
    .join(", ");
}
