import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { components } from "@/api/schema";
import { FindMusicPage } from "@/pages/find/FindMusicPage";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

type Song = components["schemas"]["YoutubeMusicSong"];
type Album = components["schemas"]["YoutubeMusicAlbum"];
type Job = components["schemas"]["YubalJob"];

const ORIGIN = window.location.origin;
const SETTINGS = `${ORIGIN}/api/yubal/settings`;
const JOBS = `${ORIGIN}/api/yubal/jobs`;
const SEARCH = `${ORIGIN}/api/find/youtube-music`;

const SONG_LINK = "https://music.youtube.com/watch?v=abc123XYZ_-";
const ALBUM_LINK = "https://music.youtube.com/playlist?list=OLAK5uy_album1";

function song(overrides: Partial<Song> = {}): Song {
  return {
    video_id: "abc123XYZ_-",
    title: "Linger",
    artists: ["Royel Otis"],
    album: "Linger (SiriusXM Studio Session)",
    duration_seconds: 186,
    explicit: false,
    available: true,
    thumbnail_url: "https://lh3.googleusercontent.com/song=w120-h120",
    url: SONG_LINK,
    ...overrides,
  };
}

function album(overrides: Partial<Album> = {}): Album {
  return {
    title: "Pratts & Pain",
    artists: ["Royel Otis"],
    year: 2024,
    kind: "Album",
    explicit: false,
    thumbnail_url: "https://lh3.googleusercontent.com/album=w120-h120",
    url: ALBUM_LINK,
    ...overrides,
  };
}

function job(overrides: Partial<Job> = {}): Job {
  return {
    id: "8f8a3c2e-1111-4a4a-9b9b-000000000001",
    url: ALBUM_LINK,
    status: "completed",
    progress: 100,
    title: "Pratts & Pain",
    artist: "Royel Otis",
    kind: "album",
    track_count: 12,
    thumbnail_url: null,
    audio_codec: "OPUS",
    audio_bitrate: 140,
    created_at: "2026-12-08T10:00:00Z",
    completed_at: "2026-12-08T10:03:00Z",
    ...overrides,
  };
}

/** yubal set up (or not), a jobs list, and a search answering `results`. Each
 * handler counts its requests, so a test can say how many were made. */
function serve({
  configured = true,
  jobs = [] as Job[],
  songs = [song()],
  albums = [album()],
}: {
  configured?: boolean;
  jobs?: Job[];
  songs?: Song[];
  albums?: Album[];
} = {}) {
  const calls = { search: [] as string[], jobs: 0 };
  server.use(
    http.get(SETTINGS, () =>
      HttpResponse.json({ base_url: configured ? "http://yubal:8000" : "", configured }),
    ),
    http.get(JOBS, () => {
      calls.jobs += 1;
      return HttpResponse.json({ jobs });
    }),
    http.get(SEARCH, ({ request }) => {
      calls.search.push(new URL(request.url).searchParams.get("q") ?? "");
      return HttpResponse.json({ songs, albums });
    }),
  );
  return calls;
}

function renderPage(route = "/find") {
  return renderWithProviders(<FindMusicPage />, { route, path: "/find" });
}

async function search(term: string) {
  const user = userEvent.setup();
  const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
  await user.type(box, term);
  await user.keyboard("{Enter}");
  return user;
}

describe("FindMusicPage", () => {
  test("names YouTube Music as its source, in one line", async () => {
    serve();
    renderPage();
    expect(screen.getByRole("heading", { level: 1, name: "Find music" })).toBeInTheDocument();
    expect(screen.getByText("Searching YouTube Music")).toBeInTheDocument();
    // One source: no tab bar with one tab.
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
  });

  test("searches on submit only, and shows the Songs and Albums sections", async () => {
    const calls = serve();
    renderPage();
    const user = userEvent.setup();
    await user.type(screen.getByRole("searchbox", { name: "Search YouTube Music" }), "linger");
    // Typing alone sends nothing: each search costs two YouTube Music calls.
    expect(calls.search).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Search" }));

    const songs = await screen.findByRole("region", { name: "Songs" });
    expect(calls.search).toEqual(["linger"]);
    const songRow = within(songs).getByRole("listitem");
    expect(within(songRow).getByText("Linger")).toBeInTheDocument();
    expect(
      within(songRow).getByText("Royel Otis · Linger (SiriusXM Studio Session)"),
    ).toBeInTheDocument();
    expect(within(songRow).getByText("3:06")).toBeInTheDocument();

    const albums = screen.getByRole("region", { name: "Albums" });
    const albumRow = within(albums).getByRole("listitem");
    expect(within(albumRow).getByText("Pratts & Pain")).toBeInTheDocument();
    expect(within(albumRow).getByText("Royel Otis")).toBeInTheDocument();
    expect(within(albumRow).getByText("Album · 2024")).toBeInTheDocument();

    // The thumbnail loads straight from the URL the server gave, lazily, as
    // decoration beside the title.
    const thumb = songRow.querySelector("img");
    expect(thumb).toHaveAttribute("src", "https://lh3.googleusercontent.com/song=w120-h120");
    expect(thumb).toHaveAttribute("loading", "lazy");
    expect(thumb).toHaveAttribute("alt", "");
  });

  test("Enter runs the search too, with the query trimmed", async () => {
    const calls = serve();
    renderPage();
    await search("  royel otis ");
    await screen.findByRole("region", { name: "Songs" });
    expect(calls.search).toEqual(["royel otis"]);
  });

  test("an empty or blank query does nothing", async () => {
    const calls = serve();
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Search" }));
    await user.type(screen.getByRole("searchbox", { name: "Search YouTube Music" }), "   ");
    await user.keyboard("{Enter}");
    expect(calls.search).toEqual([]);
    expect(screen.getByText("Search YouTube Music")).toBeInTheDocument();
  });

  test("the box stops at the server's 200-character bound", async () => {
    serve();
    renderPage();
    expect(screen.getByRole("searchbox", { name: "Search YouTube Music" })).toHaveAttribute(
      "maxlength",
      "200",
    );
  });

  test("Add sends exactly that result's link, says Sent, and refreshes Downloads", async () => {
    const calls = serve();
    const sent: unknown[] = [];
    server.use(
      http.post(JOBS, async ({ request }) => {
        sent.push(await request.json());
        return HttpResponse.json({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000002" });
      }),
    );
    renderPage("/find?q=linger");
    const albums = await screen.findByRole("region", { name: "Albums" });
    await waitFor(() => expect(calls.jobs).toBe(1));

    const user = userEvent.setup();
    await user.click(within(albums).getByRole("button", { name: "Add Pratts & Pain" }));

    expect(
      await within(albums).findByRole("button", { name: "Sent Pratts & Pain" }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(sent).toEqual([{ url: ALBUM_LINK }]);
    await waitFor(() => expect(calls.jobs).toBe(2));
    // The song's own Add is untouched: Sent belongs to the row that sent.
    expect(screen.getByRole("button", { name: "Add Linger" })).toBeEnabled();
  });

  test("a refused Add shows the server's own line under the row", async () => {
    serve();
    server.use(
      http.post(JOBS, () =>
        HttpResponse.json(
          { detail: "yubal’s queue is full. Try again when a download finishes." },
          { status: 502 },
        ),
      ),
    );
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    const user = userEvent.setup();
    await user.click(within(songs).getByRole("button", { name: "Add Linger" }));
    expect(await within(songs).findByRole("alert")).toHaveTextContent(
      "yubal’s queue is full. Try again when a download finishes.",
    );
    expect(within(songs).getByRole("button", { name: "Add Linger" })).toBeInTheDocument();
  });

  test("a song YouTube Music marks unavailable has no Add", async () => {
    serve({ songs: [song({ available: false })], albums: [] });
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    expect(within(songs).queryByRole("button")).not.toBeInTheDocument();
    expect(within(songs).getByText("Unavailable")).toBeInTheDocument();
  });

  test("until yubal is set up, Add is unavailable, one line says where, and Downloads is not fetched", async () => {
    const calls = serve({ configured: false });
    renderPage("/find?q=linger");
    const hint = await screen.findByText(/To add music, set up yubal in/);
    expect(within(hint).getByRole("link", { name: "Settings → Integrations" })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
    const add = await screen.findByRole("button", { name: "Add Linger" });
    expect(add).toBeDisabled();
    expect(add).toHaveAccessibleDescription(/To add music, set up yubal in/);
    // Search still works.
    expect(screen.getByRole("region", { name: "Albums" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Downloads" })).not.toBeInTheDocument();
    expect(calls.jobs).toBe(0);
  });

  test("a bodyless 502 from a proxy shows the fallback line, never a status", async () => {
    serve();
    server.use(http.get(SEARCH, () => new HttpResponse(null, { status: 502 })));
    renderPage("/find?q=linger");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search YouTube Music. Try again.",
    );
    expect(screen.queryByText(/502/)).not.toBeInTheDocument();
  });

  test("a search failure with a detail shows that line", async () => {
    serve();
    server.use(
      http.get(SEARCH, () =>
        HttpResponse.json(
          { detail: "YouTube Music search failed. Try again in a moment." },
          { status: 502 },
        ),
      ),
    );
    renderPage("/find?q=linger");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "YouTube Music search failed. Try again in a moment.",
    );
  });

  test("searching the same query again re-runs it", async () => {
    const calls = serve();
    renderPage("/find?q=linger");
    await screen.findByRole("region", { name: "Songs" });
    expect(calls.search).toEqual(["linger"]);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(calls.search).toEqual(["linger", "linger"]));
  });
});

describe("Downloads", () => {
  test("lists yubal's jobs with status in words; bitrate only on a completed one", async () => {
    serve({
      jobs: [
        job({
          id: "8f8a3c2e-1111-4a4a-9b9b-000000000003",
          status: "downloading",
          progress: 42,
          title: "Linger",
          // yubal could report these mid-download; they are not shown until done.
          audio_codec: "OPUS",
          audio_bitrate: 128,
        }),
        job(),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    const [active, done] = await within(downloads).findAllByRole("listitem");

    expect(within(active).getByText("Downloading")).toBeInTheDocument();
    expect(active).toHaveTextContent("Downloading · 42%");
    expect(active).not.toHaveTextContent(/kbps|Opus/);
    expect(within(active).getByRole("progressbar", { name: "Linger progress" })).toHaveAttribute(
      "aria-valuenow",
      "42",
    );

    expect(done).toHaveTextContent("Done · Opus · 140 kbps");
    expect(within(done).queryByRole("progressbar")).not.toBeInTheDocument();
  });

  test("a job yubal has not read yet shows its link as text, never as a link", async () => {
    const hostile = "javascript:alert(document.cookie)";
    serve({
      jobs: [
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000004", url: hostile, title: null, artist: null, status: "pending", progress: 0 }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000005", url: "http://example.test/x", title: null, status: "failed" }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    expect(await within(downloads).findByText(hostile)).toBeInTheDocument();
    expect(within(downloads).getByText("http://example.test/x")).toBeInTheDocument();
    expect(within(downloads).queryAllByRole("link")).toHaveLength(0);
    expect(downloads.querySelector("[href]")).toBeNull();
  });

  test("a bodyless 502 on the list shows the fallback line", async () => {
    serve();
    server.use(http.get(JOBS, () => new HttpResponse(null, { status: 502 })));
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    expect(await within(downloads).findByRole("alert")).toHaveTextContent(
      "Couldn’t load downloads.",
    );
  });

  describe("polling", () => {
    afterEach(() => {
      vi.useRealTimers();
    });

    /** Settle every pending request and TanStack's notify tick on the fake
     * clock (no waitFor: it polls on a real timer the fake clock holds). */
    async function advance(ms: number) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    }

    test("polls while a job is active and stops once none is", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
      let served = 0;
      server.use(
        http.get(SETTINGS, () => HttpResponse.json({ base_url: "http://yubal:8000", configured: true })),
        http.get(JOBS, () => {
          served += 1;
          // First read: downloading. Every read after: done.
          return HttpResponse.json({
            jobs: [served === 1 ? job({ status: "downloading", progress: 10 }) : job()],
          });
        }),
      );
      renderPage();
      for (let i = 0; i < 5; i += 1) await advance(0);
      expect(served).toBe(1);
      expect(screen.getByText("Downloading")).toBeInTheDocument();

      // The poll is 2 s: just short of it nothing is asked again.
      await advance(1_900);
      expect(served).toBe(1);
      await advance(200);
      for (let i = 0; i < 5; i += 1) await advance(0);
      expect(served).toBe(2);
      expect(screen.getByText("Done")).toBeInTheDocument();

      // Nothing active any more: a minute passes with no request.
      await advance(60_000);
      expect(served).toBe(2);
    });
  });
});
