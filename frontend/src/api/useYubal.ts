import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { client } from "@/api/client";
import { unwrap, unwrapLine } from "@/api/lib";
import type { components } from "@/api/schema";

export type YubalSettings = components["schemas"]["YubalSettings"];
export type YubalConnection = components["schemas"]["YubalConnection"];
export type YubalJob = components["schemas"]["YubalJob"];
export type YubalSent = components["schemas"]["YubalSent"];
export type YoutubeMusicSong = components["schemas"]["YoutubeMusicSong"];
export type YoutubeMusicAlbum = components["schemas"]["YoutubeMusicAlbum"];
export type YoutubeMusicAlbumTrack = components["schemas"]["YoutubeMusicAlbumTrack"];
export type YubalLive = components["schemas"]["YubalLive"];
export type YubalTotals = components["schemas"]["YubalTotals"];

const SETTINGS_KEY = ["yubal", "settings"] as const;
const JOBS_KEY = ["yubal", "jobs"] as const;

/** The longest query the search route accepts once trimmed (`app/api/find.py`
 * `MAX_QUERY_LENGTH`). The page's input stops there, so it never sends a query
 * the route would refuse with FastAPI's own 422. */
export const MAX_QUERY_LENGTH = 200;

/** How often the Downloads list refreshes while a download is active. */
export const JOBS_POLL_MS = 2_000;

/** The statuses yubal is still working through. A job in one of these is what
 * keeps the Downloads list polling; `completed`, `failed` and `cancelled` are
 * final. */
const ACTIVE_STATUSES: ReadonlySet<YubalJob["status"]> = new Set([
  "pending",
  "fetching_info",
  "downloading",
  "importing",
]);

function isActiveJob(job: YubalJob): boolean {
  return ACTIVE_STATUSES.has(job.status);
}

export function useYubalSettings() {
  return useQuery({
    queryKey: SETTINGS_KEY,
    queryFn: async () =>
      unwrap(await client.GET("/api/yubal/settings"), "Failed to load yubal settings"),
  });
}

export function useSaveYubalSettings() {
  const qc = useQueryClient();
  return useMutation<YubalSettings, Error, string>({
    mutationFn: async (baseUrl) =>
      unwrap(
        await client.PUT("/api/yubal/settings", { body: { base_url: baseUrl } }),
        "Save failed",
      ),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: SETTINGS_KEY });
      // A new address is a different yubal: its downloads are not the old one's.
      void qc.invalidateQueries({ queryKey: JOBS_KEY });
    },
  });
}

export function useTestYubal() {
  return useMutation<YubalConnection, Error, void>({
    mutationFn: async () => unwrap(await client.POST("/api/yubal/test"), "Test failed"),
  });
}

/** yubal's downloads, newest first. Call it only once yubal is set up (the
 * page mounts the list only then): before that the route would only answer
 * 409.
 *
 * Refreshes while any download is still active, and stops once none is:
 * yubal's own live feed (`/api/jobs/sse`) is not proxied, so this poll is the
 * only way the list moves. It also stops after a failed read, which leaves the
 * error line and its Retry on screen rather than hammering a yubal that is
 * down; a successful Retry starts it again. */
export function useYubalJobs() {
  return useQuery({
    queryKey: JOBS_KEY,
    queryFn: () => unwrapLine(client.GET("/api/yubal/jobs"), "Couldn’t load downloads."),
    refetchInterval: (query) => {
      if (query.state.status === "error") return false;
      return query.state.data?.jobs.some(isActiveJob) ? JOBS_POLL_MS : false;
    },
  });
}

/** Send one result's link to yubal. On success the Downloads list refetches,
 * so the new job appears (and, being pending, starts the poll). */
export function useSendToYubal() {
  const qc = useQueryClient();
  return useMutation<YubalSent, Error, string>({
    mutationFn: (url) =>
      unwrapLine(client.POST("/api/yubal/jobs", { body: { url } }), "Couldn’t send to yubal."),
    onSuccess: () => void qc.invalidateQueries({ queryKey: JOBS_KEY }),
  });
}

function youtubeMusicSearchQuery(q: string) {
  return queryOptions({
    queryKey: ["find", "youtube-music", q] as const,
    queryFn: () =>
      unwrapLine(
        client.POST("/api/find/youtube-music", { body: { q } }),
        "Couldn’t search YouTube Music. Try again.",
      ),
    retry: false,
    // An answer is kept for the session and never goes stale with time, so a
    // refocus, a reconnect or opening the page again sends nothing. Infinity,
    // not "static": deleting an album or an artist invalidates every query, and
    // that one still sends the search again, for its library badges.
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/** Search YouTube Music for songs and albums. Runs only for a non-empty query;
 * the page sets `q` on submit, never per keystroke (each search is two YouTube
 * Music calls, about 2 s).
 *
 * One try: a failed search is the user's to repeat, and each failure is a line
 * in the activity history. TanStack counts a query with no data as stale
 * whatever `staleTime` says, so a refocus, a reconnect, a remount or coming back
 * to the query would each send it again; a failed search is disabled instead,
 * which stops all four. `refetch` and {@link useRepeatYoutubeMusicSearch} still
 * send it. */
export function useYoutubeMusicSearch(q: string) {
  return useQuery({
    ...youtubeMusicSearchQuery(q),
    enabled: (query) => q.length > 0 && query.state.status !== "error",
  });
}

/** Send a search the user submitted, also one that failed before, which
 * {@link useYoutubeMusicSearch} would only show the error of (TanStack counts a
 * failed query as stale). One that was answered comes from the cache, and that
 * hook joins one that is under way. */
export function useRepeatYoutubeMusicSearch() {
  const qc = useQueryClient();
  return (q: string) => {
    // The failure is the query's own error, which the page shows.
    void qc.query(youtubeMusicSearchQuery(q)).catch(() => undefined);
  };
}

/** One album's tracks from YouTube Music, by the album's playlist id
 * (`OLAK5uy_…`). The caller mounts it only once the list is opened, so it is
 * never read for every row. An album's tracks do not change, so a read that
 * succeeded is kept for the session: never stale (no refetch on refocus or on
 * reopening the list) and never collected while closed. One try, like the
 * search: a failed read is not retried on its own. A failed read has no data,
 * though, and TanStack counts a query with no data as stale whatever
 * `staleTime` says, so it is read again on a refocus or on reopening the list,
 * as well as by Retry. */
export function useYoutubeMusicAlbumTracks(playlistId: string) {
  return useQuery({
    queryKey: ["find", "youtube-music", "album-tracks", playlistId],
    queryFn: () =>
      unwrapLine(
        client.GET("/api/find/youtube-music/albums/{playlist_id}/tracks", {
          params: { path: { playlist_id: playlistId } },
        }),
        "Couldn’t load the tracks.",
      ),
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}
