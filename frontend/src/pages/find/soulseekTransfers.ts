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

/** The name slskd saves a folder's files under: the last part of the peer's
 * path (`<downloads>/<its source folder's name>/`). Files outside any folder
 * have none. */
export function folderName(path: string): string {
  const parts = path.split("\\").filter((part) => part !== "");
  return parts.at(-1) ?? "No folder";
}

/** "17.4 MB/s": bytes per second through the app's byte formatter. */
export function formatSpeed(bytesPerSecond: number): string {
  return `${formatBytes(Math.max(0, Math.round(bytesPerSecond)))}/s`;
}

/** A percent as a whole number from 0 to 100. */
export function wholePercent(percent: number): number {
  return Math.min(100, Math.max(0, Math.round(percent)));
}

/** One file's line: its state, and while it downloads its percent and speed. */
export function fileLine(file: SoulseekTransfer): string {
  const word = STATE_WORDS[file.state];
  if (file.state !== "downloading") return word;
  return [word, `${wholePercent(file.percent)}%`, formatSpeed(file.speed)].join(SEGMENT_SEP);
}

export type FolderSummary = Readonly<{
  /** The folder in one word: downloading while any file is, queued while any
   * waits, and once none does, done when every file is, failed when any
   * failed, cancelled otherwise. */
  state: TransferState;
  /** "28 files" when every file is in that one state; otherwise how many are
   * done, and how many failed or were cancelled. */
  detail: string;
  /** How far the folder is, by bytes, 0 to 100: done files count whole, the
   * one downloading by its percent. */
  percent: number;
  /** What the folder is downloading at, in bytes per second. */
  speed: number;
}>;

/** A folder of downloads as one line: what a long list shows until the
 * folder is opened. A peer sends one file at a time, so a folder being
 * downloaded reads "Downloading" with the rest of it still queued. */
export function folderSummary(files: readonly SoulseekTransfer[]): FolderSummary {
  const count = (state: TransferState) => files.filter((file) => file.state === state).length;
  const done = count("done");
  const failed = count("failed");
  const cancelled = count("cancelled");
  let state: TransferState;
  if (count("downloading") > 0) state = "downloading";
  else if (count("queued") > 0) state = "queued";
  else if (done === files.length) state = "done";
  else if (failed > 0) state = "failed";
  else state = "cancelled";

  const total = files.length;
  const detail =
    count(state) === total
      ? `${total.toLocaleString("en-US")} ${plural(total, "file")}`
      : [
          `${done.toLocaleString("en-US")} of ${total.toLocaleString("en-US")} done`,
          failed > 0 ? `${failed.toLocaleString("en-US")} failed` : null,
          cancelled > 0 ? `${cancelled.toLocaleString("en-US")} cancelled` : null,
        ]
          .filter((part): part is string => part !== null)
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
