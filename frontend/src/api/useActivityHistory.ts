import {
  keepPreviousData,
  queryOptions,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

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

/** How long the page's hooks leave a list alone: one read by
 * {@link useReadLonger} is the list the page then shows, not a reason to read
 * it twice. Opening the page reads whatever this says (`refetchOnMount`). */
const LIST_STALE_MS = 30_000;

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

/** The first `limit` rows, in as many requests as the server's cap needs. The
 * first piece says how many rows there are, and the rest are read together:
 * bounded by that total, because the limit can come from the address bar. A job
 * that starts between two of them moves a row onto both, so a row is kept once.
 * One piece that fails fails the whole read. */
async function readRows<T extends { id: number }>(
  limit: number,
  readPage: (offset: number, limit: number) => Promise<Rows<T>>,
): Promise<Rows<T>> {
  const readPiece = (offset: number) =>
    readPage(offset, Math.min(MAX_ROWS_PER_REQUEST, limit - offset));
  const first = await readPiece(0);
  const offsets: number[] = [];
  for (
    let offset = MAX_ROWS_PER_REQUEST;
    offset < Math.min(limit, first.total);
    offset += MAX_ROWS_PER_REQUEST
  ) {
    offsets.push(offset);
  }
  // In the order of the offsets, whichever answers first.
  const rest = await Promise.all(offsets.map(readPiece));
  const rows = new Map<number, T>();
  for (const page of [first, ...rest]) {
    for (const row of page.rows) rows.set(row.id, row);
  }
  return { total: (rest.at(-1) ?? first).total, rows: [...rows.values()] };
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
    refetchOnMount: "always",
    refetchInterval: running ? RUNNING_POLL_MS : IDLE_POLL_MS,
  });
}

interface RunsView {
  limit: number;
  problemsOnly: boolean;
}

interface ItemsView {
  result: "ok" | "problem";
  limit: number;
  /** In the key, so a job that ends is read one last time. */
  running: boolean;
}

function runsQuery({ limit, problemsOnly }: RunsView) {
  return queryOptions({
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
    staleTime: LIST_STALE_MS,
  });
}

function itemsQuery(runId: number, { result, limit, running }: ItemsView) {
  return queryOptions({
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
    staleTime: LIST_STALE_MS,
  });
}

/** The newest `limit` jobs. The other filter keeps the list before it on screen
 * until its own arrives (`isPlaceholderData`). */
export function useActivityRuns(view: RunsView) {
  return useQuery({
    ...runsQuery(view),
    // A job can have started since the page was last open.
    refetchOnMount: "always",
    placeholderData: keepPreviousData,
    refetchInterval: (query) => activityPollMs(query.state.data?.rows),
  });
}

/** The first `limit` successes or problems of one job, read once `enabled`. */
export function useRunItems(
  runId: number,
  { enabled, ...view }: ItemsView & { enabled: boolean },
) {
  return useQuery({
    ...itemsQuery(runId, view),
    enabled,
    placeholderData: keepPreviousData,
    refetchInterval: view.running ? RUNNING_POLL_MS : false,
  });
}

/**
 * Reads a longer list into the cache, for a "Show more" that moves the page on
 * to it only once it is there. The promise rejects when the read fails.
 *
 * Always from the server (`staleTime: 0`): a longer list still in the cache can
 * be older than the shorter one on screen.
 *
 * Not by raising the limit first: `keepPreviousData` holds the shorter list
 * while the longer one is pending and drops it when that read fails
 * (`query-core/src/queryObserver.ts`, `createResult`: `status === 'pending'`).
 */
export function useReadLonger() {
  const queryClient = useQueryClient();
  return {
    runs: (view: RunsView) =>
      queryClient.query({ ...runsQuery(view), staleTime: 0 }),
    items: (runId: number, view: ItemsView) =>
      queryClient.query({ ...itemsQuery(runId, view), staleTime: 0 }),
  };
}
