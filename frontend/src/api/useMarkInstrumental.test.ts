import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { createElement, type ReactNode } from "react";
import { describe, expect, it } from "vitest";

import { UnauthenticatedError } from "@/api/authStore";
import type { components } from "@/api/schema";
import {
  MarkFailedError,
  useMarkInstrumental,
  type InstrumentalMarkResult,
} from "@/api/useMarkInstrumental";
import { server } from "@/test/msw-server";

type AlbumDetail = components["schemas"]["AlbumDetail"];

const MARK_URL = `${window.location.origin}/api/albums/7/lyrics/instrumental`;

const before: AlbumDetail = {
  id: 7, album_artist: "Radiohead", title: "Kid A", year: 2000, track_count: 1,
  genre: null, mb_albumid: null, outside_library: null,
  tracks: [
    {
      id: 5, title: "Treefingers", track: 5, disc: 1, duration_seconds: 222,
      artist: "Radiohead", mb_trackid: null, has_lyrics: false, instrumental: false, lyrics_file_only: false,
    },
  ],
};
const after: AlbumDetail = {
  ...before,
  tracks: before.tracks.map((t) => ({ ...t, instrumental: true })),
};

/** The hook over a cache that holds the album and one list that shows it. */
function setup() {
  const qc = new QueryClient();
  qc.setQueryData(["album", 7], before);
  qc.setQueryData(["albums", {}], []);
  const { result } = renderHook(() => useMarkInstrumental(7), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: qc }, children),
  });
  const listIsStale = () => qc.getQueryState(["albums", {}])?.isInvalidated;
  return { qc, result, listIsStale };
}

async function failWith(respond: () => Response) {
  server.use(http.post(MARK_URL, respond));
  const hook = setup();
  hook.result.current.mutate({ instrumental: true, track_ids: [5] });
  await waitFor(() => expect(hook.result.current.isError).toBe(true));
  return { ...hook, error: hook.result.current.error };
}

describe("useMarkInstrumental", () => {
  it.each([
    { instrumental: true, track_ids: [5] },
    { instrumental: false, track_ids: null },
  ])("sends %o as it is, and puts the answer in the cache", async (body) => {
    let sent: unknown;
    server.use(
      http.post(MARK_URL, async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json<InstrumentalMarkResult>({
          album: after, changed: 1, skipped_with_lyrics: 0,
        });
      }),
    );
    const { qc, result, listIsStale } = setup();
    expect(listIsStale()).toBe(false);

    result.current.mutate(body);
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(sent).toEqual(body);
    expect(qc.getQueryData(["album", 7])).toEqual(after);
    expect(listIsStale()).toBe(true);
  });

  it.each([
    [404, "This album is no longer in your library."],
    [409, "A library operation is in progress. Try again when it finishes."],
    [422, "That track is no longer on this album. Reload the page."],
  ])("says a %i in words and leaves the cache alone", async (status, message) => {
    const { qc, error, listIsStale } = await failWith(() =>
      HttpResponse.json({ detail: "track 5 is not in album" }, { status }),
    );
    expect(error).toEqual(new MarkFailedError(message));
    expect(qc.getQueryData(["album", 7])).toEqual(before);
    expect(listIsStale()).toBe(false);
  });

  it("keeps the 500's recovery line and refetches, as some tracks may have changed", async () => {
    const { error, listIsStale } = await failWith(() =>
      HttpResponse.json(
        {
          detail: {
            message: "Couldn’t change the instrumental mark: disk full",
            recovery: "Some tracks may have changed. Check the list, then try again.",
          },
        },
        { status: 500 },
      ),
    );
    expect(error?.message).toBe("Couldn’t change the instrumental mark: disk full");
    expect((error as MarkFailedError).recovery).toBe(
      "Some tracks may have changed. Check the list, then try again.",
    );
    expect(listIsStale()).toBe(true);
  });

  it("has a sentence for an answer that is not ours", async () => {
    const { error, listIsStale } = await failWith(
      () => new HttpResponse("<h1>Bad gateway</h1>", { status: 502 }),
    );
    expect(error).toEqual(
      new MarkFailedError("Couldn’t change the instrumental mark. Try again."),
    );
    expect(listIsStale()).toBe(false);
  });

  it("says so when the server cannot be reached", async () => {
    const { error } = await failWith(() => HttpResponse.error());
    expect(error?.message).toBe("Couldn’t reach the server. Try again.");
  });

  it("leaves a 401 to the sign-in bounce", async () => {
    const { error } = await failWith(() =>
      HttpResponse.json({ detail: "Sign in" }, { status: 401 }),
    );
    expect(error).toBeInstanceOf(UnauthenticatedError);
  });
});
