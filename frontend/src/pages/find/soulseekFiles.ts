import type { SoulseekFile, SoulseekFolder, SoulseekPerson } from "@/api/useSoulseek";
import { formatBytes, formatDuration, SEGMENT_SEP } from "@/lib/format";

/** How the result cards are ordered, as slskd's page offers: upload speed,
 * fastest first (its default), or queue, shortest first. */
export type SoulseekSort = "speed" | "queue";

/** The cards shown before "Show more", and how many more each press adds
 * (slskd's page: 5, then 5 at a time). The Downloads list shows its finished
 * folders the same way. */
export const PAGE_SIZE = 5;

/** A file's key within one person's results: slskd's own filename, the folder
 * and the name joined at a backslash (`backend/app/models/soulseek.py`), so it
 * is unique per person. */
export function fileKey(path: string, name: string): string {
  return path === "" ? name : `${path}\\${name}`;
}

/** The people to show, in order. Speed sorts fastest first, queue shortest
 * first; ties keep slskd's order. With `hideNoFreeSlot`, people who cannot
 * start an upload now are left out. */
export function arrangePeople(
  people: readonly SoulseekPerson[],
  sort: SoulseekSort,
  hideNoFreeSlot: boolean,
): SoulseekPerson[] {
  const shown = hideNoFreeSlot ? people.filter((person) => person.free_slot) : [...people];
  return shown.sort(
    sort === "speed"
      ? (a, b) => b.upload_speed - a.upload_speed
      : (a, b) => a.queue_length - b.queue_length,
  );
}

const collator = new Intl.Collator(undefined, { numeric: true });

/** A folder's files by name, as slskd's page lists them, with numbers read as
 * numbers so "2 …" comes before "10 …". The result table, Download's request
 * and the Downloads list all use this one order. */
export function sortFiles<T extends Readonly<{ name: string }>>(files: readonly T[]): T[] {
  return [...files].sort((a, b) => collator.compare(a.name, b.name));
}

/** A file's quality as slskd's page shows it: `16/44.1kHz` for lossless,
 * `320 kbps` for lossy, `245 kbps, VBR` for a variable rate, and nothing when
 * the person's client sent neither (slskd `lib/util.js` `formatAttributes`).
 * `kbps` where slskd writes `Kbps`: the page's one spelling, as the YouTube
 * Music Downloads list writes it. */
export function formatAttributes(file: SoulseekFile): string {
  if (file.bit_depth && file.sample_rate) {
    return `${file.bit_depth}/${file.sample_rate / 1000}kHz`;
  }
  if (!file.bit_rate) return "";
  return file.is_variable_bit_rate ? `${file.bit_rate} kbps, VBR` : `${file.bit_rate} kbps`;
}

/** Size, attributes and length on one line: the narrow screen's stand-in for
 * the three columns it drops. */
export function fileFacts(file: SoulseekFile): string {
  return [formatBytes(file.size), formatAttributes(file), formatLength(file.length)]
    .filter((part) => part !== "")
    .join(SEGMENT_SEP);
}

/** A file's length as `m:ss`, or nothing when the person's client sent none. */
export function formatLength(seconds: number | null): string {
  return seconds === null ? "" : formatDuration(seconds);
}

/** "Upload speed 17.4 MB/s · Free slot: yes · Queue 0": slskd's line under a
 * person's name. Each segment's spaces are non-breaking, so a narrow card
 * breaks the line only between segments, never inside "Free slot: yes" or
 * "17.4 MB/s". */
export function personFacts(person: SoulseekPerson): string {
  return [
    `Upload speed ${formatBytes(person.upload_speed)}/s`,
    `Free slot: ${person.free_slot ? "yes" : "no"}`,
    `Queue ${person.queue_length}`,
  ]
    .map((segment) => segment.replaceAll(" ", "\u00a0"))
    .join(SEGMENT_SEP);
}

/** The ticked files among the folders on screen, as a download sends them:
 * each folder's in the table's order (by name), so slskd queues an album in
 * track order. A key whose file is no longer listed (a folder read again
 * without it) is not ticked, so it is neither counted nor sent. */
export function tickedFiles(
  folders: readonly SoulseekFolder[],
  ticked: ReadonlySet<string>,
): { folder: string; name: string; size: number }[] {
  return folders.flatMap((folder) =>
    sortFiles(folder.files)
      .filter((file) => ticked.has(fileKey(folder.path, file.name)))
      .map((file) => ({ folder: folder.path, name: file.name, size: file.size })),
  );
}

/** A folder as a read of it lists it, over what the search listed. Many peers
 * answer a folder read with no attributes and no length, so a file the search
 * already listed keeps the search's attributes when the reply shows none, and
 * its length when the reply has none. Everything else is the reply's; a file
 * only the read found is as the reply gave it. */
export function withRead(listed: SoulseekFolder, read: SoulseekFolder): SoulseekFolder {
  const known = new Map(listed.files.map((file) => [file.name, file]));
  return {
    ...read,
    files: read.files.map((file) => {
      const was = known.get(file.name);
      if (was === undefined) return file;
      // As a group: a reply's `is_variable_bit_rate` means nothing without
      // its bit rate.
      const attributes = formatAttributes(file) === "" ? was : file;
      return {
        ...file,
        bit_rate: attributes.bit_rate,
        bit_depth: attributes.bit_depth,
        sample_rate: attributes.sample_rate,
        is_variable_bit_rate: attributes.is_variable_bit_rate,
        length: file.length ?? was.length,
      };
    }),
  };
}

/** How many files a folder read found that the search had not listed, by
 * name: a read as long as the listing can still hold a new file, in place of
 * one that left. */
export function newFileCount(listed: SoulseekFolder, read: SoulseekFolder): number {
  const known = new Set(listed.files.map((file) => file.name));
  return read.files.filter((file) => !known.has(file.name)).length;
}

/** The header box of a folder's table: every file ticked, some, or none. */
export function folderTick(
  keys: readonly string[],
  ticked: ReadonlySet<string>,
): boolean | "indeterminate" {
  const count = keys.filter((key) => ticked.has(key)).length;
  if (count === 0) return false;
  return count === keys.length ? true : "indeterminate";
}

/** "12 queued." or "10 queued, 2 not queued.": slskd skips a file it is
 * already downloading, so a file it did not take is "not queued", never
 * "failed". */
export function queuedLine({ queued, failed }: { queued: number; failed: number }): string {
  return failed === 0 ? `${queued} queued.` : `${queued} queued, ${failed} not queued.`;
}
