import { useInfiniteQuery } from "@tanstack/react-query";

import { client } from "@/api/client";
import { unwrap } from "@/api/lib";
import type { components } from "@/api/schema";

/** One record of the log (generated contract). */
export type ActivityLogLine = components["schemas"]["ActivityLogLine"];
/** One page of the log, newest first (generated). */
export type ActivityLogPage = components["schemas"]["ActivityLogPage"];

/**
 * The log, newest first, a page at a time.
 *
 * Lines must not move under someone reading them, so nothing reads it again on
 * its own: no timer, not the window's focus, not the connection coming back.
 * The one exception is a library delete that ends while this is open: it
 * invalidates every query (`useDeleteLibrary`), this one with them.
 * Opening it does, and so does `refetch`, which reads every page on screen in
 * order, each from where the new one before it ends.
 *
 * One read at a time: TanStack drops a running `fetchNextPage` without a word
 * when `refetch` starts, and the other way round (`query-core/src/query.ts`,
 * `fetch`), so a caller offers neither while `isFetching`.
 */
export function useActivityLog({ problemsOnly }: { problemsOnly: boolean }) {
  return useInfiniteQuery({
    queryKey: ["activity", "log", problemsOnly],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await client.GET("/api/activity/log", {
          params: { query: { before: pageParam, problems_only: problemsOnly } },
        }),
        "Failed to load the log",
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.older ?? undefined,
    // Read on every opening, and when the filter brings back a list left
    // less than the app's 30 s ago: that changes the key without a mount.
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}
