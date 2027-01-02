import { formatTimestamp } from "@/lib/format";
import { daysAgo } from "@/lib/useRecentFolders";

/** The hour and minute of a wire timestamp, in this browser's time zone. */
export function clockTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { timeStyle: "short" });
}

/** The same with the second: log lines come many to a minute. */
export function clockSeconds(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { timeStyle: "medium" });
}

/** When a log line was written: the time alone today, and the day with it on
 * any other day, since the log can hold several. */
export function lineTime(iso: string, now: Date = new Date()): string {
  if (daysAgo(Date.parse(iso), now) === 0) return clockSeconds(iso);
  return new Date(iso).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** When a job started: "Today 14:02", "Yesterday 22:10", then the date. */
export function startedLabel(iso: string, now: Date = new Date()): string {
  const days = daysAgo(Date.parse(iso), now);
  if (days === 0) return `Today ${clockTime(iso)}`;
  if (days === 1) return `Yesterday ${clockTime(iso)}`;
  return formatTimestamp(iso);
}

/** How long a job took: "48s", "3m 12s", "1h 5m", as the import page prints it
 * while the job runs (`elapsedLabel`, which has nothing to say under 30 s, so
 * it is not called here). Anything shorter than a second reads "1s". */
export function formatElapsed(seconds: number): string {
  const total = Math.max(1, Math.floor(seconds));
  const hours = Math.floor(total / 3_600);
  const minutes = Math.floor((total % 3_600) / 60);
  const parts =
    hours > 0
      ? [`${hours}h`, minutes > 0 && `${minutes}m`]
      : [minutes > 0 && `${minutes}m`, total % 60 > 0 && `${total % 60}s`];
  return parts.filter(Boolean).join("\u00a0");
}

/** The time between two wire timestamps, in words. */
export function elapsed(from: string, to: string): string {
  return formatElapsed((Date.parse(to) - Date.parse(from)) / 1_000);
}
