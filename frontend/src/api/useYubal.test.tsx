import {
  focusManager,
  onlineManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { delay, http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { components } from "@/api/schema";
import { useYoutubeMusicAlbumTracks, useYoutubeMusicSearch } from "@/api/useYubal";
import { server } from "@/test/msw-server";

type AlbumTracks = components["schemas"]["YoutubeMusicAlbumTracks"];

const TRACKS = `${window.location.origin}/api/find/youtube-music/albums/:playlistId/tracks`;
const SEARCH = `${window.location.origin}/api/find/youtube-music`;
const ALBUM_ID = "OLAK5uy_album1";
const BODY: AlbumTracks = {
  artists: ["Royel Otis"],
  duration_seconds: 192,
  tracks: [
    {
      number: 1,
      title: "Fried Rice",
      artists: ["Royel Otis"],
      duration_seconds: 192,
      explicit: false,
      available: true,
    },
  ],
};

// A client with TanStack's DEFAULT options (three retries, five minutes to
// collection), not the test helper's retry-free one: what each test pins is
// decided by the hook's own options alone.
let client: QueryClient;

function wrapper({ children }: Readonly<{ children: ReactNode }>) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

afterEach(async () => {
  vi.useRealTimers();
  focusManager.setFocused(undefined);
  onlineManager.setOnline(true);
  await client.cancelQueries();
  client.clear();
});

describe("useYoutubeMusicAlbumTracks", () => {
  test("a closed list is still there after TanStack's five minutes, and reopening asks nothing", async () => {
    client = new QueryClient();
    let reads = 0;
    server.use(
      http.get(TRACKS, () => {
        reads += 1;
        return HttpResponse.json(BODY);
      }),
    );
    const opened = renderHook(() => useYoutubeMusicAlbumTracks(ALBUM_ID), { wrapper });
    await waitFor(() => expect(opened.result.current.isSuccess).toBe(true));

    // Closing the list unmounts the read: TanStack would collect it 5 minutes
    // later (a fake setTimeout here) unless the hook says never.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    opened.unmount();
    vi.advanceTimersByTime(5 * 60_000 + 1_000);
    vi.useRealTimers();

    const reopened = renderHook(() => useYoutubeMusicAlbumTracks(ALBUM_ID), { wrapper });
    // There at once, from the cache...
    expect(reopened.result.current.data).toEqual(BODY);
    await delay(20);
    // ...and not read again.
    expect(reads).toBe(1);
  });

  test("a failed read is not tried again on its own", async () => {
    client = new QueryClient();
    // An id of its own, so a read another test left in flight is not counted.
    const failingId = "OLAK5uy_album2";
    let reads = 0;
    server.use(
      http.get(TRACKS, ({ params }) => {
        if (params.playlistId === failingId) reads += 1;
        return new HttpResponse(null, { status: 502 });
      }),
    );
    const { result } = renderHook(() => useYoutubeMusicAlbumTracks(failingId), { wrapper });
    // The first failure is the last: with a retry left, it would still be
    // pending here, waiting to try again.
    await waitFor(() => expect(result.current.failureCount).toBe(1));
    expect(result.current.isError).toBe(true);
    expect(reads).toBe(1);
  });
});

describe("useYoutubeMusicSearch", () => {
  /** A client and a server whose every search fails, counting them. */
  function failing() {
    client = new QueryClient();
    const sent: string[] = [];
    server.use(
      http.post(SEARCH, async ({ request }) => {
        sent.push(((await request.json()) as { q: string }).q);
        return new HttpResponse(null, { status: 502 });
      }),
    );
    return sent;
  }

  /** The same, with a server that answers every search. */
  function answering() {
    client = new QueryClient();
    const sent: string[] = [];
    server.use(
      http.post(SEARCH, async ({ request }) => {
        sent.push(((await request.json()) as { q: string }).q);
        return HttpResponse.json({ songs: [], albums: [], library_checked: true });
      }),
    );
    return sent;
  }

  // Each send is two calls to YouTube Music, and each failure is a line in the
  // activity history, so nothing but the owner may send one again.
  const HAPPENINGS: [string, (search: ReturnType<typeof open>) => void][] = [
    [
      "the window gets focus back",
      () => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      },
    ],
    [
      "the network comes back",
      () => {
        onlineManager.setOnline(false);
        onlineManager.setOnline(true);
      },
    ],
    [
      "the page is opened again",
      (search) => {
        search.unmount();
        open("linger");
      },
    ],
    [
      "the other source was on screen meanwhile",
      (search) => {
        search.rerender("");
        search.rerender("linger");
      },
    ],
  ];

  test.each(HAPPENINGS)("an answered search is not sent again when %s, an hour on", async (_, happens) => {
    const sent = answering();
    const search = open("linger");
    await waitFor(() => expect(search.result.current.isSuccess).toBe(true));
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(Date.now() + 60 * 60_000);
    happens(search);
    await delay(30);
    expect(sent).toEqual(["linger"]);
  });

  test("an answer is still there when the page is opened again after TanStack's five minutes", async () => {
    const sent = answering();
    const search = open("linger");
    await waitFor(() => expect(search.result.current.isSuccess).toBe(true));
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    search.unmount();
    vi.advanceTimersByTime(5 * 60_000 + 1_000);
    vi.useRealTimers();
    expect(open("linger").result.current.isSuccess).toBe(true);
    await delay(30);
    expect(sent).toEqual(["linger"]);
  });

  test("deleting an album sends the search on screen again, for its library badges", async () => {
    const sent = answering();
    const search = open("linger");
    await waitFor(() => expect(search.result.current.isSuccess).toBe(true));
    // What `useDeleteAlbum` does.
    await client.invalidateQueries();
    expect(sent).toEqual(["linger", "linger"]);
  });

  test.each(HAPPENINGS)("a failed search is not sent again when %s", async (_, happens) => {
    const sent = failing();
    const search = open("linger");
    await waitFor(() => expect(search.result.current.isError).toBe(true));
    happens(search);
    await delay(30);
    expect(sent).toEqual(["linger"]);
  });

  test("it is sent again when the owner asks", async () => {
    const sent = failing();
    const search = open("linger");
    await waitFor(() => expect(search.result.current.isError).toBe(true));
    await search.result.current.refetch();
    expect(sent).toEqual(["linger", "linger"]);
  });

  function open(q: string) {
    return renderHook((query: string) => useYoutubeMusicSearch(query), {
      wrapper,
      initialProps: q,
    });
  }
});
