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
    refetchOnMount: "always",
    // The filter changes the key without a mount, which `refetchOnMount` does
    // not cover: a list left less than 30 s ago would come back as it was.
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}
