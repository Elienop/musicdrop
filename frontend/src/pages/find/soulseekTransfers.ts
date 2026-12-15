import type { SoulseekTransfer } from "@/api/useSoulseek";
import { formatBytes, plural, SEGMENT_SEP } from "@/lib/format";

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
