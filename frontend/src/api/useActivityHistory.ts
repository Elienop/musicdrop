import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { client } from "@/api/client";
import { unwrap } from "@/api/lib";
import type { components } from "@/api/schema";

/** One job in the history, with its first problems (generated contract). */
export type ActivityRun = components["schemas"]["ActivityRun"];
/** What happened to one album, track, artist or service (generated). */
export type ActivityItem = components["schemas"]["ActivityItem"];
/** The figures above the history (generated). */
export type ActivitySummary = components["schemas"]["ActivitySummary"];

const RUNNING_POLL_MS = 3_000;
const IDLE_POLL_MS = 30_000;

/** The most rows one request may ask for; the server answers 422 past it. */
const MAX_ROWS_PER_REQUEST = 200;

/** How soon to read the history again: a running job's line is still moving. */
export function activityPollMs(
  runs: readonly { outcome: string }[] | undefined,
): number {
  return (runs ?? []).some((run) => run.outcome === "running")
    ? RUNNING_POLL_MS
    : IDLE_POLL_MS;
}

interface Rows<T> {
  total: number;
  rows: T[];
}

/** The first `limit` rows, in as many requests as the server's cap needs. A job
 * that starts between two of them moves a row onto both, so a row is kept once.
 * Bounded by `total`, because the limit can come from the address bar. */
async function readRows<T extends { id: number }>(
  limit: number,
  readPage: (offset: number, limit: number) => Promise<Rows<T>>,
): Promise<Rows<T>> {
  const rows = new Map<number, T>();
  let total = 0;
  let offset = 0;
  do {
    const size = Math.min(MAX_ROWS_PER_REQUEST, limit - offset);
    const page = await readPage(offset, size);
    for (const row of page.rows) rows.set(row.id, row);
    total = page.total;
    offset += size;
  } while (offset < Math.min(limit, total));
  return { total, rows: [...rows.values()] };
}

/** The three figures. `running`: a job is running, so they can move with it. */
export function useActivitySummary({ running }: { running: boolean }) {
  return useQuery({
    queryKey: ["activity", "summary"],
    queryFn: async () =>
      unwrap(
        await client.GET("/api/activity/summary"),
        "Failed to load the activity figures",
      ),
    refetchInterval: running ? RUNNING_POLL_MS : IDLE_POLL_MS,
  });
}

/** The newest `limit` jobs. A longer or a filtered list keeps the one before it
 * on screen until it arrives (`isPlaceholderData`). */
export function useActivityRuns({
  limit,
  problemsOnly,
}: {
  limit: number;
  problemsOnly: boolean;
}) {
  return useQuery({
    queryKey: ["activity", "runs", problemsOnly, limit],
    queryFn: () =>
      readRows(limit, async (offset, size) => {
        const page = unwrap(
          await client.GET("/api/activity/runs", {
            params: {
              query: { offset, limit: size, problems_only: problemsOnly },
            },
          }),
          "Failed to load the activity history",
        );
        return { total: page.total, rows: page.runs };
      }),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => activityPollMs(query.state.data?.rows),
  });
}

/** The first `limit` successes or problems of one job, read once `enabled`.
 * `running` is in the key, so a job that ends is read one last time. */
export function useRunItems(
  runId: number,
  {
    result,
    limit,
    enabled,
    running,
  }: {
    result: "ok" | "problem";
    limit: number;
    enabled: boolean;
    running: boolean;
  },
) {
  return useQuery({
    queryKey: ["activity", "items", runId, result, limit, running],
    queryFn: () =>
      readRows(limit, async (offset, size) => {
        const page = unwrap(
          await client.GET("/api/activity/runs/{run_id}/items", {
            params: {
              path: { run_id: runId },
              query: { result, offset, limit: size },
            },
          }),
          "Failed to load the job's list",
        );
        return { total: page.total, rows: page.items };
      }),
    enabled,
    placeholderData: keepPreviousData,
    refetchInterval: running ? RUNNING_POLL_MS : false,
  });
}
