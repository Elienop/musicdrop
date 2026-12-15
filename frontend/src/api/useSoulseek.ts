import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { client } from "@/api/client";
import { unwrapLine } from "@/api/lib";
import type { components } from "@/api/schema";

export type SoulseekPerson = components["schemas"]["SoulseekPerson"];
export type SoulseekFolder = components["schemas"]["SoulseekFolder"];
export type SoulseekFile = components["schemas"]["SoulseekFile"];
export type SoulseekQueued = components["schemas"]["SoulseekQueued"];
export type SoulseekDownloadRequest = components["schemas"]["SoulseekDownloadRequest"];
export type SoulseekDownloads = components["schemas"]["SoulseekDownloads"];
export type SoulseekTransferFolder = components["schemas"]["SoulseekTransferFolder"];
export type SoulseekTransfer = components["schemas"]["SoulseekTransfer"];

/** Whether slskd is logged in to Soulseek, or `not_set_up` when the
 * connection route answers 409 (slskd's address or API key is empty). */
export type SoulseekStatus = components["schemas"]["SoulseekConnection"]["status"] | "not_set_up";

/** The most files one download request may carry
 * (`backend/app/models/soulseek.py` `MAX_DOWNLOAD_FILES`). A card with more
 * ticked says so instead of sending what the route refuses with a raw 422. */
export const MAX_DOWNLOAD_FILES = 1000;

/** How often the connection is read again while slskd is connecting. */
export const CONNECTION_POLL_MS = 1_000;

/** How often the Downloads list is read again while a file is queued or
 * downloading: the YouTube Music list's pace (`JOBS_POLL_MS`). */
export const DOWNLOADS_POLL_MS = 2_000;

// Both under "slskd": saving slskd's settings re-reads everything that came
// from the old address or key (`useSaveSlskdSettings`).
const CONNECTION_KEY = ["slskd", "connection"] as const;
const DOWNLOADS_KEY = ["slskd", "downloads"] as const;

async function readConnection(): Promise<SoulseekStatus> {
  const request = client.GET("/api/slskd/connection");
  // A 409 is the one refusal the page words itself, with a link to the
  // settings; every other failure is the route's own line.
  const answer = await request.catch(() => undefined);
  if (answer?.response.status === 409) return "not_set_up";
  const { status } = await unwrapLine(request, "Couldn’t check slskd’s connection.");
  return status;
}

const connectionQuery = queryOptions({ queryKey: CONNECTION_KEY, queryFn: readConnection });

/** Whether slskd is connected to Soulseek. Read again every second while it
 * is connecting, and not after a failed read (the line's Retry does that). */
export function useSoulseekConnection(enabled: boolean) {
  return useQuery({
    ...connectionQuery,
    enabled,
    refetchInterval: (query) =>
      query.state.status !== "error" && query.state.data === "connecting"
        ? CONNECTION_POLL_MS
        : false,
  });
}

/** A request whose success has no body (204): `unwrapLine`, with the success
 * itself as the data, so a failure still throws the route's own line. */
async function sent(
  request: Promise<{ error?: unknown; response: Response }>,
  fallback: string,
): Promise<void> {
  await unwrapLine(
    request.then((answer) => ({ ...answer, data: answer.response.ok })),
    fallback,
  );
}

/** Connect slskd to Soulseek (`true`) or disconnect it (`false`). Pending
 * until the connection has been read again, so the button keeps its spinner
 * until the line can say what happened. */
export function useSetSoulseekConnection() {
  const qc = useQueryClient();
  return useMutation<void, Error, boolean>({
    mutationFn: (connect) =>
      connect
        ? sent(client.POST("/api/slskd/connection"), "Couldn’t connect slskd.")
        : sent(client.DELETE("/api/slskd/connection"), "Couldn’t disconnect slskd."),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTION_KEY }),
  });
}

function searchQuery(q: string) {
  return queryOptions({
    queryKey: ["find", "soulseek", q] as const,
    queryFn: () =>
      unwrapLine(
        client.POST("/api/find/soulseek", { body: { q } }),
        "Couldn’t search Soulseek. Try again.",
      ),
    retry: false,
    // A search's answer is kept for the session: each one makes slskd ask the
    // whole network under the owner's name. "static", not Infinity: a bare
    // `invalidateQueries()` (deleting an album does one) beats Infinity and
    // would make the next switch or submit send it again; "static" is checked
    // before invalidation. Never read on its own: `useSoulseekSearch` is
    // disabled, so only `useRunSoulseekSearch` sends one.
    staleTime: "static",
    gcTime: Infinity,
  });
}

/**
 * A Soulseek search's answer, from the cache only. It never sends anything:
 * not on mount, refocus, reconnect or a re-render (it is disabled), so the one
 * way a search is sent is {@link useRunSoulseekSearch}, which the page calls
 * on the owner's act. A query nobody has run in this session reads as pending
 * with nothing fetching.
 */
export function useSoulseekSearch(q: string) {
  return useQuery({ ...searchQuery(q), enabled: false });
}

/**
 * Send a Soulseek search for `q`, only while slskd is connected. A query
 * already answered comes from the cache unless `again` (the owner pressed
 * Search or Retry on it). A search already running is joined, not repeated.
 *
 * When the connection is not yet known (switching to Soulseek for the first
 * time) it is read first; known and connected, the search starts in this
 * call (`query` fetches before its first await), so the page goes straight to
 * "Searching". The promise never rejects: a failed search is the query's
 * error, which the page shows.
 */
export function useRunSoulseekSearch() {
  const qc = useQueryClient();
  return (q: string, again: boolean): Promise<void> => {
    const search = () =>
      qc.query({ ...searchQuery(q), staleTime: again ? 0 : "static" }).then(
        () => undefined,
        () => undefined,
      );
    const connection = qc.getQueryState(connectionQuery.queryKey);
    const known = connection?.data;
    // A read that failed after one that said "connected" still holds that
    // answer: the page then shows the failure and blocks Search, so this
    // sends nothing either.
    if (known === "connected" && connection?.status !== "error") return search();
    if (known !== undefined) return Promise.resolve();
    return qc.query(connectionQuery).then(
      (status) => (status === "connected" ? search() : undefined),
      () => undefined,
    );
  };
}

/** Every file in one of a person's folders, read from the results of the
 * search for `q`. Disabled: the folder is read only when the owner presses
 * "Search for additional files in this folder" (`refetch`).
 *
 * The read belongs to that search, as on slskd's own page, which keeps it in
 * the state of its one search result (slskd 0.26.2 `Response.jsx:83-84,
 * 115-116`): its key sits under the search's, so a later search that lists the
 * same person and folder starts without it, and the same search run again
 * keeps it. Kept as long as the search's answer is, for the session. */
export function soulseekFolderQuery(q: string, username: string, path: string) {
  return queryOptions({
    queryKey: ["find", "soulseek", q, "folder", username, path] as const,
    queryFn: () =>
      unwrapLine(
        client.POST("/api/find/soulseek/folder", { body: { username, folder: path } }),
        "Couldn’t get more files from this folder. Try again later.",
      ),
    enabled: false,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/** Queue one person's files in slskd, as one request. When slskd queued at
 * least one, the Downloads list is read again, so the new files appear and,
 * being queued, start its poll. */
export function useSoulseekDownload() {
  const qc = useQueryClient();
  return useMutation<SoulseekQueued, Error, SoulseekDownloadRequest>({
    mutationFn: (body) =>
      unwrapLine(
        client.POST("/api/find/soulseek/downloads", { body }),
        "Couldn’t send these to slskd.",
      ),
    onSuccess: ({ queued }) => {
      if (queued > 0) void qc.invalidateQueries({ queryKey: DOWNLOADS_KEY });
    },
  });
}

/** slskd's downloads, grouped per person and folder, in slskd's order. Call it
 * only once slskd is set up (the page mounts the list only then): before that
 * the route would only answer 409.
 *
 * Read again every few seconds while a file is queued or downloading
 * (`active`), and not once none is: slskd keeps finished downloads in its list
 * until they are cleared there, and they do not move. It also stops after a
 * failed read, leaving the error line and its Retry on screen; a successful
 * Retry starts it again. */
export function useSoulseekDownloads() {
  return useQuery({
    queryKey: DOWNLOADS_KEY,
    queryFn: () =>
      unwrapLine(client.GET("/api/find/soulseek/downloads"), "Couldn’t load downloads."),
    refetchInterval: (query) => {
      if (query.state.status === "error") return false;
      return query.state.data?.active === true ? DOWNLOADS_POLL_MS : false;
    },
  });
}
