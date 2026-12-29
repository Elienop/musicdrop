import type { SoulseekDownloads, SoulseekTransfer } from "@/api/useSoulseek";
import { formatBytes, plural, SEGMENT_SEP } from "@/lib/format";
import { PAGE_SIZE } from "@/pages/find/soulseekFiles";

export type TransferState = SoulseekTransfer["state"];

/** A download's state in one word, as the YouTube Music list words its own. */
export const STATE_WORDS: Record<TransferState, string> = {
  queued: "Queued",
  downloading: "Downloading",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** A folder by the peer's full path, as slskd's own Transfers page and the
 * result cards show it: its last part alone ("CD1") would read the same for
 * two albums. That last part is only where slskd saves the files by default
 * (`transfers.download.destination.subdirectory`, `${SOURCE_DIRECTORY}`,
 * slskd 0.26.2 `Options.cs:1042`), which slskd's settings can change. Files
 * outside any folder have no path. */
export function folderName(path: string): string {
  return path === "" ? "No folder" : path;
}

/** "17.4 MB/s": bytes per second through the app's byte formatter. */
export function formatSpeed(bytesPerSecond: number): string {
  return `${formatBytes(Math.max(0, Math.round(bytesPerSecond)))}/s`;
}

/** A percent as a whole number from 0 to 100. */
export function wholePercent(percent: number): number {
  return Math.min(100, Math.max(0, Math.round(percent)));
}

/** One file's line: its state, and while it downloads its percent. Not its
 * speed: a peer sends one file at a time, so the folder's speed beside the
 * bar is this file's. Once its folder has nothing queued or downloading
 * (`folderFinished`), a file that arrived has no line (null): the folder keeps
 * only what did not arrive, as a finished YouTube Music download keeps only
 * its "Failed" marks (owner, 2026-12-12, `YubalDownloads.tsx`). */
export function fileLine(file: SoulseekTransfer, folderFinished: boolean): string | null {
  if (folderFinished && file.state === "done") return null;
  const word = STATE_WORDS[file.state];
  if (file.state !== "downloading") return word;
  return [word, `${wholePercent(file.percent)}%`].join(SEGMENT_SEP);
}

export type FolderSummary = Readonly<{
  /** The folder in one word. Downloading once a file is arriving or has
   * arrived and some are still unfinished, so the word holds between two files
   * (a peer sends one at a time, and the next reads queued for a moment)
   * rather than flipping to Queued and back; queued while files wait and none
   * has arrived, even when others failed or were cancelled (a person who
   * refused some files is not sending the rest); and once none is unfinished,
   * done when any file arrived, failed when none did and some failed,
   * cancelled otherwise. */
  state: TransferState;
  /** "28 files" when every file is in that one state; otherwise how many are
   * done ("26 of 28" when the word is Done), and how many failed or were
   * cancelled. Each segment's spaces are non-breaking, so a narrow line breaks
   * only between segments. */
  detail: string;
  /** How far the folder is, by bytes, 0 to 100: done files count whole, the
   * one downloading by its percent. */
  percent: number;
  /** What the folder is downloading at, in bytes per second. */
  speed: number;
}>;

/** A folder of downloads as one line: what a long list shows until the
 * folder is opened. A peer sends one file at a time, so a folder being
 * downloaded reads "Downloading" with the rest of it still queued. A finished
 * folder that lost some files reads like a finished YouTube Music download
 * with failed tracks: "Done · 26 of 28 · 2 failed". */
export function folderSummary(files: readonly SoulseekTransfer[]): FolderSummary {
  const count = (state: TransferState) => files.filter((file) => file.state === state).length;
  const queued = count("queued");
  const done = count("done");
  const failed = count("failed");
  const cancelled = count("cancelled");
  const total = files.length;
  let state: TransferState;
  if (count("downloading") > 0 || (queued > 0 && done > 0)) state = "downloading";
  else if (queued > 0) state = "queued";
  else if (done > 0) state = "done";
  else if (failed > 0) state = "failed";
  else state = "cancelled";

  const n = (value: number) => value.toLocaleString("en-US");
  const detail = (
    count(state) === total
      ? [`${n(total)} ${plural(total, "file")}`]
      : [
          state === "done" ? `${n(done)} of ${n(total)}` : `${n(done)} of ${n(total)} done`,
          failed > 0 ? `${n(failed)} failed` : null,
          cancelled > 0 ? `${n(cancelled)} cancelled` : null,
        ].filter((part): part is string => part !== null)
  )
    .map((segment) => segment.replaceAll(" ", "\u00a0"))
    .join(SEGMENT_SEP);

  const size = files.reduce((sum, file) => sum + file.size, 0);
  const got = files.reduce((sum, file) => {
    if (file.state === "done") return sum + file.size;
    if (file.state === "downloading") return sum + (file.size * wholePercent(file.percent)) / 100;
    return sum;
  }, 0);
  const speed = files
    .filter((file) => file.state === "downloading")
    .reduce((sum, file) => sum + file.speed, 0);
  return { state, detail, percent: size === 0 ? 0 : wholePercent((got / size) * 100), speed };
}

/** Whether a folder in this state has nothing queued or downloading. */
export function isFinished(state: TransferState): boolean {
  return state !== "queued" && state !== "downloading";
}

/** When a folder's downloads ended: its latest file's time, in milliseconds,
 * or null when no file has one that reads. Never compared as text: slskd trims
 * trailing zeros, so "…13Z" would sort after "…13.5Z". Folded, not spread into
 * `Math.max`: a spread of some 125,000 times throws. */
export function endedAt(files: readonly SoulseekTransfer[]): number | null {
  const times = files
    .map((file) => (file.ended_at === null ? Number.NaN : Date.parse(file.ended_at)))
    .filter((time) => !Number.isNaN(time));
  return times.length === 0
    ? null
    : times.reduce((latest, time) => Math.max(latest, time), Number.NEGATIVE_INFINITY);
}

/** Newest first; an unknown time after every known one. Ties, and the unknown
 * among themselves, keep their order. */
function newestFirst<T extends Readonly<{ ended: number | null }>>(items: readonly T[]): T[] {
  return [...items].sort((a, b) => {
    if (a.ended === null || b.ended === null) {
      return Number(a.ended === null) - Number(b.ended === null);
    }
    return b.ended - a.ended;
  });
}

/** One person's folder, across the whole list: two people can share a path. */
export function folderKey(username: string, path: string): string {
  return JSON.stringify([username, path]);
}

export type ArrangedDownloads = Readonly<{
  /** The people and folders on screen, in order. */
  people: SoulseekDownloads["people"];
  /** How many folders "Show more" still holds back. */
  left: number;
  /** The `shown` that reveals the next `PAGE_SIZE` of them. */
  next: number;
}>;

/**
 * slskd's downloads as the page shows them (owner, 2026-12-29). slskd lists
 * them oldest first and keeps them until they are cleared there.
 *
 * - One block per person. People with a folder queued or downloading come
 *   first, in slskd's order; then the rest, by their newest finished folder,
 *   on screen or not (so Show more never reorders the blocks).
 * - In a block, unfinished folders in slskd's order, then finished ones,
 *   newest first.
 * - Of the finished folders, the `shown` newest across everyone are on screen,
 *   wherever their blocks are: a folder that just finished is among the
 *   newest, so it stays (unless more than `shown` finish in one read, or
 *   slskd gave it no time that reads). A folder with a failed file is always
 *   on screen and takes none of those places.
 * - A folder the owner has opened here (`opened`, by `folderKey`; open now or
 *   not) stays when newer ones push it past `shown`.
 * - A person with no folder on screen is left out.
 */
export function arrangeDownloads(
  people: SoulseekDownloads["people"],
  shown: number,
  opened: ReadonlyMap<string, boolean>,
): ArrangedDownloads {
  const blocks = people.map(({ username, folders }) => {
    const read = folders.map((folder) => ({
      folder,
      key: folderKey(username, folder.path),
      finished: isFinished(folderSummary(folder.files).state),
      failed: folder.files.some((file) => file.state === "failed"),
      ended: endedAt(folder.files),
    }));
    const unfinished = read.filter((folder) => !folder.finished);
    const finished = newestFirst(read.filter((folder) => folder.finished));
    return {
      username,
      unfinished,
      finished,
      ended: finished[0]?.ended ?? null,
    };
  });

  const capped = newestFirst(
    blocks.flatMap((block) => block.finished.filter((folder) => !folder.failed)),
  );
  const held = capped.filter((folder, rank) => rank >= shown && !opened.has(folder.key));
  const heldKeys = new Set(held.map((folder) => folder.key));
  // Past any opened folder among them, so a press adds its full five.
  const last = held[Math.min(PAGE_SIZE, held.length) - 1];
  const next = Math.max(shown + PAGE_SIZE, last === undefined ? 0 : capped.indexOf(last) + 1);

  const ordered = [
    ...blocks.filter((block) => block.unfinished.length > 0),
    ...newestFirst(blocks.filter((block) => block.unfinished.length === 0)),
  ];
  return {
    people: ordered
      .map(({ username, unfinished, finished }) => ({
        username,
        folders: [...unfinished, ...finished]
          .filter((folder) => !heldKeys.has(folder.key))
          .map((folder) => folder.folder),
      }))
      .filter((person) => person.folders.length > 0),
    left: held.length,
    next,
  };
}
