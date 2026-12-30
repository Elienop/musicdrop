import { useMutation, useQueryClient } from "@tanstack/react-query";

import { UnauthenticatedError } from "@/api/authStore";
import { client } from "@/api/client";
import { detailMessage } from "@/api/lib";
import type { components } from "@/api/schema";
import { invalidateLibraryContent } from "@/api/useEventStream";

/** Which tracks to mark, or to take the mark back from (generated contract). */
export type InstrumentalMarkRequest = components["schemas"]["InstrumentalMarkRequest"];
/** The album after the change (generated contract). */
export type InstrumentalMarkResult = components["schemas"]["InstrumentalMarkResult"];

/** A refused or failed mark. `recovery` is the server's hint on a write that
 * stopped part-way (the 500), null for every other failure. */
export class MarkFailedError extends Error {
  readonly recovery: string | null;
  constructor(message: string, recovery: string | null = null, options?: ErrorOptions) {
    super(message, options);
    this.name = "MarkFailedError";
    this.recovery = recovery;
  }
}

/** Our own sentence where the server's is a machine's ("album 7 not found",
 * "track 9 is not in album"). */
const REFUSALS: Partial<Record<number, string>> = {
  404: "This album is no longer in your library.",
  409: "A library operation is in progress. Try again when it finishes.",
  422: "That track is no longer on this album. Reload the page.",
};

/** The `recovery` half of the 500's `{detail: {message, recovery}}` body, whose
 * `message` half `detailMessage` reads. Null for any other shape, or a blank. */
function recoveryLine(body: unknown): string | null {
  const detail = (body as { detail?: unknown } | undefined)?.detail;
  if (!detail || typeof detail !== "object" || !("recovery" in detail)) return null;
  const { recovery } = detail;
  return typeof recovery === "string" && recovery.trim() !== "" ? recovery : null;
}

/** Mark tracks of one album instrumental by hand, or take the mark back. */
export function useMarkInstrumental(albumId: number) {
  const queryClient = useQueryClient();
  return useMutation<InstrumentalMarkResult, Error, InstrumentalMarkRequest>({
    mutationFn: async (body) => {
      const request = client.POST("/api/albums/{album_id}/lyrics/instrumental", {
        params: { path: { album_id: albumId } },
        body,
      });
      const { data, error, response } = await request.catch((cause: unknown) => {
        // The sign-in bounce reads this class.
        if (cause instanceof UnauthenticatedError) throw cause;
        throw new MarkFailedError("Couldn’t reach the server. Try again.", null, { cause });
      });
      if (!response.ok || !data) {
        throw new MarkFailedError(
          REFUSALS[response.status] ??
            detailMessage(error) ??
            "Couldn’t change the instrumental mark. Try again.",
          recoveryLine(error),
        );
      }
      return data;
    },
    onSuccess: (result) => {
      // The answer is the whole album, so the page shows it without waiting for
      // the refetch the invalidation starts.
      queryClient.setQueryData(["album", albumId], result.album);
      invalidateLibraryContent(queryClient);
    },
    onError: (error) => {
      // Only this failure is known to have stopped part-way. A lost answer may
      // have been written too, but a refetch that also failed would replace the
      // page; the event stream or a retry puts it right.
      if (error instanceof MarkFailedError && error.recovery !== null) {
        invalidateLibraryContent(queryClient);
      }
    },
  });
}
