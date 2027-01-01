import { formatTimestamp } from "@/lib/format";
import { daysAgo } from "@/lib/useRecentFolders";

/** The hour and minute of a wire timestamp, in this browser's time zone. */
export function clockTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { timeStyle: "short" });
}

/** When a job started: "Today 14:02", "Yesterday 22:10", then the date. */
export function startedLabel(iso: string, now: Date = new Date()): string {
  const days = daysAgo(Date.parse(iso), now);
  if (days === 0) return `Today ${clockTime(iso)}`;
  if (days === 1) return `Yesterday ${clockTime(iso)}`;
  return formatTimestamp(iso);
}

/** How long a job took: "48 s", "3 min 12 s", "1 h 5 min". Anything shorter
 * than a second reads "1 s". */
export function formatElapsed(seconds: number): string {
  const total = Math.max(1, Math.round(seconds));
  const hours = Math.floor(total / 3_600);
  const minutes = Math.floor((total % 3_600) / 60);
  const parts =
    hours > 0
      ? [`${hours} h`, minutes > 0 && `${minutes} min`]
      : [minutes > 0 && `${minutes} min`, total % 60 > 0 && `${total % 60} s`];
  return parts.filter(Boolean).join(" ");
}

/** The time between two wire timestamps, in words. */
export function elapsed(from: string, to: string): string {
  return formatElapsed((Date.parse(to) - Date.parse(from)) / 1_000);
}
