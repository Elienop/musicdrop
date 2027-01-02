import { http, HttpResponse } from "msw";

import type { ActivityLogLine, ActivityLogPage } from "@/api/useActivityLog";
import { server } from "@/test/msw-server";

export const LOG_URL = `${window.location.origin}/api/activity/log`;

/** A page is 50 lines, as the route's default. */
const PAGE = 50;

/** Line `n` of a log: a higher `n` is newer, as its stamp says. */
export function logLine(
  n: number,
  over: Partial<ActivityLogLine> = {},
): ActivityLogLine {
  const second = `2027-01-02T09:30:00.${String(n).padStart(9, "0")}`;
  return {
    // As the route writes and accepts it.
    id: `${second}Z`,
    // Six digits of the nine, so neighbours share it.
    at: `${second.slice(0, -3)}Z`,
    level: "INFO",
    logger: "app.main",
    text: `Line ${n}`,
    ...over,
  };
}

/** `count` lines, newest first: "Line 120", "Line 119", … */
export function logLines(
  count: number,
  over: Partial<ActivityLogLine> = {},
): ActivityLogLine[] {
  return Array.from({ length: count }, (_, i) => logLine(count - i, over));
}

/** Serves `lines` as the route does, by cursor, and keeps each query it was
 * asked. The array is read on every request, so a test can add to it. */
export function serveLog(
  lines: ActivityLogLine[],
  over: Partial<ActivityLogPage> = {},
): string[] {
  const asked: string[] = [];
  server.use(
    http.get(LOG_URL, ({ request }) => {
      const url = new URL(request.url);
      asked.push(url.search);
      const before = url.searchParams.get("before");
      const from =
        before === null ? 0 : lines.findIndex((line) => line.id === before) + 1;
      // No file holds that line any more: a clean end.
      const gone = before !== null && from === 0;
      const wanted = (gone ? [] : lines.slice(from)).filter(
        (line) =>
          url.searchParams.get("problems_only") !== "true" ||
          line.level !== "INFO",
      );
      const page = wanted.slice(0, PAGE);
      return HttpResponse.json({
        available: true,
        write_failed: false,
        lines: page,
        older: wanted.length > PAGE ? (page.at(-1)?.id ?? null) : null,
        ...over,
      } satisfies ActivityLogPage);
    }),
  );
  return asked;
}

/** Holds the next answer of the log until `release` is called. */
export function holdNextLogRead() {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let waiting = true;
  server.use(
    http.get(LOG_URL, async () => {
      if (waiting) {
        waiting = false;
        await held;
      }
      // Nothing returned: the handler behind this one answers.
    }),
  );
  return () => release();
}

/** Fails the next read of the log, and only that one. */
export function failNextLogRead() {
  server.use(
    http.get(LOG_URL, () => new HttpResponse(null, { status: 500 }), {
      once: true,
    }),
  );
}
