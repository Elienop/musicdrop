import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { client } from "@/api/client";
import { unwrap } from "@/api/lib";
import type { components } from "@/api/schema";
import { throwIfRefused } from "@/api/useImport";

export type SlskdSettings = components["schemas"]["SlskdSettings"];
export type SlskdConnection = components["schemas"]["SlskdConnection"];
export type SlskdSettingsUpdate = components["schemas"]["SlskdSettingsUpdate"];
export type ReviewInboxResponse =
  components["schemas"]["ReviewInboxResponse"];

async function fetchSlskdSettings(): Promise<SlskdSettings> {
  return unwrap(await client.GET("/api/slskd/settings"), "Failed to load slskd settings");
}

export function useSlskdSettings() {
  return useQuery({ queryKey: ["slskd", "settings"], queryFn: fetchSlskdSettings });
}

export function useSaveSlskdSettings() {
  const qc = useQueryClient();
  return useMutation<SlskdSettings, Error, SlskdSettingsUpdate>({
    mutationFn: async (body) =>
      unwrap(await client.PUT("/api/slskd/settings", { body }), "Save failed"),
    // Everything under "slskd": the Soulseek side's connection and Downloads
    // came from the old address or key (a "set up slskd" line would otherwise
    // outlive the setup it asks for).
    onSettled: () => void qc.invalidateQueries({ queryKey: ["slskd"] }),
  });
}

export function useTestSlskd() {
  return useMutation<SlskdConnection, Error, void>({
    mutationFn: async () =>
      unwrap(await client.POST("/api/slskd/test"), "Test failed"),
  });
}

/** Start an attended import of the fixed slskd inbox (one-click set-aside review).
 *
 * The server resolves the inbox path — none is sent from the browser. A
 * non-empty inbox returns `started: true` with the `job_id` to navigate to; an
 * empty inbox returns `started: false` (a no-op, not an error). A 409, 422 or
 * 503 carrying the server's own sentence throws THAT, not the generic one — see
 * {@link throwIfRefused}; a bodyless refusal still surfaces as a plain Error.
 * The 422 (added 2026-09-20) is every folder handed over being gone, OR one of
 * them being there but unreadable — a permissions fault on the share carries
 * its own sentence rather than the plural one — OR (2026-09-25) one of them
 * being or holding the library, MusicDrop's own data or slskd's folder, which
 * refuses the whole start with that sentence. */
export function useReviewInbox() {
  const qc = useQueryClient();
  return useMutation<ReviewInboxResponse, Error, void>({
    mutationFn: async () => {
      const result = await client.POST("/api/acquisition/review-inbox");
      throwIfRefused(result);
      return unwrap(result, "Failed to start inbox review");
    },
    // Refresh the backlog + the import gate whatever the outcome (a start changed
    // the inbox; an empty result / 409 should re-sync the list and the gate).
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["inbox-items"] });
      void qc.invalidateQueries({ queryKey: ["active-import"] });
    },
  });
}
