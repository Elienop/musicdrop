import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { useNavigate } from "react-router";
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
    library: null,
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
    library: null,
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
  libraryChecked = true,
}: {
  configured?: boolean;
  jobs?: Job[];
  songs?: Song[];
  albums?: Album[];
  libraryChecked?: boolean;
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
      return HttpResponse.json({ songs, albums, library_checked: libraryChecked });
    }),
  );
  return calls;
}

function renderPage(route = "/find") {
  return renderWithProviders(<FindMusicPage />, { route, path: "/find" });
}

/** The page plus a Back button: a URL change that does not come from the box. */
function PageWithBack() {
  const navigate = useNavigate();
  return (
    <>
      <FindMusicPage />
      <button type="button" onClick={() => void navigate(-1)}>
        Back
      </button>
    </>
  );
}

/** Answer each POST to the jobs route; `posts` counts them. */
function servePosts() {
  const posts: unknown[] = [];
  server.use(
    http.post(JOBS, async ({ request }) => {
      posts.push(await request.json());
      return HttpResponse.json({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000002" });
    }),
  );
  return posts;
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
    expect(screen.getByText("YouTube Music")).toBeInTheDocument();
    // One source: no tab bar with one tab.
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    // The header has a search box too: this one says what it searches.
    // The placeholder is only what to type — "Search YouTube Music" was
    // clipped to "Search YouTube M" in the 320 px box and repeated the
    // header, so the label does the naming and the hint stays short.
    expect(screen.getByRole("searchbox", { name: "Search YouTube Music" })).toHaveAttribute(
      "placeholder",
      "Song or album",
    );
  });

  // The header's line is PageHeader's polite live region: a search that
  // answers is announced with its count, nothing found included.
  test("the header's line says how many results a search found", async () => {
    serve({ songs: [song()], albums: [album()] });
    const { unmount } = renderPage("/find?q=linger");
    expect(await screen.findByText("2 results · YouTube Music")).toBeInTheDocument();
    unmount();

    serve({ songs: [], albums: [] });
    renderPage("/find?q=nothing");
    expect(await screen.findByText("0 results · YouTube Music")).toBeInTheDocument();
  });

  test("a search running again with results on screen shows the spinner on Search", async () => {
    serve();
    let release = () => {};
    renderPage("/find?q=linger");
    await screen.findByRole("region", { name: "Songs" });
    const button = screen.getByRole("button", { name: "Search" });
    expect(button.querySelector(".animate-spin")).toBeNull();

    server.use(
      http.get(SEARCH, async () => {
        await new Promise<void>((resolve) => {
          release = resolve;
        });
        return HttpResponse.json({ songs: [song()], albums: [album()] });
      }),
    );
    const user = userEvent.setup();
    await user.click(button);
    await waitFor(() => expect(button.querySelector(".animate-spin")).not.toBeNull());
    // The old results stay while it runs.
    expect(screen.getByRole("region", { name: "Songs" })).toBeInTheDocument();
    release();
    await waitFor(() => expect(button.querySelector(".animate-spin")).toBeNull());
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
    expect(screen.getByText("Find songs and albums to download.")).toBeInTheDocument();
  });

  // The box shows the query whose results are on screen, even when the URL
  // changes without it (Back, a link).
  test("Back puts the previous query back in the box", async () => {
    serve();
    renderWithProviders(<PageWithBack />, { route: "/find?q=linger", path: "/find" });
    await screen.findByRole("region", { name: "Songs" });
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    expect(box).toHaveValue("linger");

    const user = userEvent.setup();
    await user.clear(box);
    await user.type(box, "royel otis{Enter}");
    await waitFor(() => expect(box).toHaveValue("royel otis"));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(box).toHaveValue("linger"));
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
    const sent = servePosts();
    renderPage("/find?q=linger");
    const albums = await screen.findByRole("region", { name: "Albums" });
    await waitFor(() => expect(calls.jobs).toBe(1));

    const user = userEvent.setup();
    await user.click(within(albums).getByRole("button", { name: "Add Pratts & Pain" }));

    expect(
      await within(albums).findByRole("button", { name: "Sent Pratts & Pain" }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(sent).toEqual([{ url: ALBUM_LINK }]);
    // Announced from a region that was there before it changed.
    expect(within(albums).getByRole("status")).toHaveTextContent("Sent Pratts & Pain to yubal");
    await waitFor(() => expect(calls.jobs).toBe(2));
    // The song's own Add is untouched: Sent belongs to the row that sent.
    expect(screen.getByRole("button", { name: "Add Linger" })).toBeEnabled();
  });

  test("while sending, Add keeps its word and its name, and stays focused", async () => {
    serve();
    let release = () => {};
    server.use(
      http.post(JOBS, async () => {
        await new Promise<void>((resolve) => {
          release = resolve;
        });
        return HttpResponse.json({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000002" });
      }),
    );
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    const add = within(songs).getByRole("button", { name: "Add Linger" });
    const user = userEvent.setup();
    await user.click(add);

    await waitFor(() => expect(add).toHaveAttribute("aria-disabled", "true"));
    expect(add).toHaveAccessibleName("Add Linger");
    expect(add).toHaveTextContent(/^Add$/);
    expect(add).toHaveFocus();
    release();
    await waitFor(() => expect(add).toHaveAccessibleName("Sent Linger"));
    expect(add).toHaveFocus();
  });

  // aria-disabled keeps Add focusable, so Enter, Space or a click still reach
  // its handler: the handler's own guard is what stops a second send.
  test("a pending or Sent Add sends nothing more", async () => {
    serve();
    let release = () => {};
    const posts: unknown[] = [];
    server.use(
      http.post(JOBS, async ({ request }) => {
        posts.push(await request.json());
        await new Promise<void>((resolve) => {
          release = resolve;
        });
        return HttpResponse.json({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000002" });
      }),
    );
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    const add = within(songs).getByRole("button", { name: "Add Linger" });
    const user = userEvent.setup();
    await user.click(add);
    await waitFor(() => expect(posts).toHaveLength(1));

    // Pending: a click and Enter on the focused button.
    await user.click(add);
    await user.keyboard("{Enter}");
    release();
    await waitFor(() => expect(add).toHaveAccessibleName("Sent Linger"));

    // Sent: Space, Enter and a click.
    add.focus();
    await user.keyboard(" ");
    await user.keyboard("{Enter}");
    await user.click(add);
    await delay(20);
    expect(posts).toHaveLength(1);
  });

  test("an explicit result says so, in a badge", async () => {
    serve({
      songs: [song({ explicit: true }), song({ video_id: "clean", url: `${SONG_LINK}x`, explicit: false })],
      albums: [album({ explicit: true })],
    });
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    const [explicitRow, cleanRow] = within(songs).getAllByRole("listitem");
    expect(within(explicitRow).getByText("Explicit")).toHaveClass("sr-only");
    expect(within(explicitRow).getByText("E")).toBeInTheDocument();
    expect(within(cleanRow).queryByText("Explicit")).not.toBeInTheDocument();
    const albums = screen.getByRole("region", { name: "Albums" });
    expect(within(albums).getByText("Explicit")).toBeInTheDocument();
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
    expect(within(hint).getByRole("link", { name: "Settings → Sources" })).toHaveAttribute(
      "href",
      "/settings/sources",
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

  test("a search that fails outright shows the fallback line, never the browser's words", async () => {
    serve();
    server.use(http.get(SEARCH, () => HttpResponse.error()));
    renderPage("/find?q=linger");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search YouTube Music. Try again.",
    );
    expect(screen.queryByText(/fetch/i)).not.toBeInTheDocument();
  });

  // U+0085 survives JavaScript's trim, and pydantic strips it, so the route
  // answers with FastAPI's own validation array (measured 2026-12-08). Its
  // `msg` is machine copy; the page shows its own line.
  test("FastAPI's own validation reply shows the fallback line, not its machine copy", async () => {
    serve();
    server.use(
      http.get(SEARCH, () =>
        HttpResponse.json(
          {
            detail: [
              {
                type: "string_too_short",
                loc: ["query", "q"],
                msg: "String should have at least 1 character",
                input: "",
                ctx: { min_length: 1 },
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderPage("/find?q=%C2%85");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search YouTube Music. Try again.",
    );
    expect(screen.queryByText(/String should have/)).not.toBeInTheDocument();
  });

  test("when yubal's setup can't be read, a banner says so and Retry reads it again", async () => {
    serve();
    let settingsReads = 0;
    server.use(
      http.get(SETTINGS, () => {
        settingsReads += 1;
        return settingsReads === 1
          ? new HttpResponse(null, { status: 500 })
          : HttpResponse.json({ base_url: "http://yubal:8000", configured: true });
      }),
    );
    renderPage("/find?q=linger");
    const banner = await screen.findByText("Couldn’t check yubal’s setup.");
    // No setup line (yubal may well be set up), and Add points at nothing.
    expect(screen.queryByText(/To add music, set up yubal in/)).not.toBeInTheDocument();
    const add = await screen.findByRole("button", { name: "Add Linger" });
    expect(add).toBeDisabled();
    expect(add).not.toHaveAttribute("aria-describedby");

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(banner).not.toBeInTheDocument());
    expect(settingsReads).toBe(2);
    await waitFor(() => expect(add).toBeEnabled());
  });

  test("while yubal's setup loads, Add points at no setup line", async () => {
    serve();
    server.use(http.get(SETTINGS, () => new Promise<never>(() => {})));
    renderPage("/find?q=linger");
    const add = await screen.findByRole("button", { name: "Add Linger" });
    expect(add).toBeDisabled();
    expect(add).not.toHaveAttribute("aria-describedby");
  });

  // jsdom has no layout, so this pins the class: without Downloads there is
  // no second column for the page to leave empty.
  test("the Downloads column exists only when Downloads does", async () => {
    serve({ configured: false });
    const { container, unmount } = renderPage("/find");
    await screen.findByText(/To add music, set up yubal in/);
    expect(container.querySelector("[class*='grid-cols']")).toBeNull();
    unmount();

    serve();
    const next = renderPage("/find");
    await screen.findByRole("region", { name: "Downloads" });
    expect(next.container.querySelector("[class*='xl:grid-cols-[minmax(0,1fr)_24rem]']")).not.toBeNull();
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

  describe("library", () => {
    test("a song in the library says so on a line of its own", async () => {
      serve({ songs: [song({ library: "in_library" })], albums: [] });
      renderPage("/find?q=linger");
      const songs = await screen.findByRole("region", { name: "Songs" });
      const badge = within(songs).getByText("In your library");
      // A line of its own under the row: not the title line, not the length's.
      expect(badge.parentElement).toHaveTextContent(/^In your library$/);
      expect(within(songs).queryByText("Other version in library")).not.toBeInTheDocument();
    });

    test("a song whose other version is in the library says that instead", async () => {
      serve({ songs: [song({ library: "other_version" })], albums: [] });
      renderPage("/find?q=linger");
      const songs = await screen.findByRole("region", { name: "Songs" });
      expect(within(songs).getByText("Other version in library")).toBeInTheDocument();
      expect(within(songs).queryByText("In your library")).not.toBeInTheDocument();
    });

    test("a song not in the library, or not checked, has no library badge", async () => {
      serve({
        songs: [
          song({ library: "not_in_library" }),
          song({ library: null, title: "Kool Aid", url: `${SONG_LINK}2` }),
        ],
        albums: [],
      });
      renderPage("/find?q=linger");
      const songs = await screen.findByRole("region", { name: "Songs" });
      expect(within(songs).getByText("Kool Aid")).toBeInTheDocument();
      expect(within(songs).queryByText("In your library")).not.toBeInTheDocument();
      expect(within(songs).queryByText("Other version in library")).not.toBeInTheDocument();
    });

    test("an album in the library says so", async () => {
      serve({ songs: [], albums: [album({ library: "in_library" })] });
      renderPage("/find?q=pratts");
      const albums = await screen.findByRole("region", { name: "Albums" });
      expect(within(albums).getByText("In your library")).toBeInTheDocument();
    });

    // The badge's line sits after the Add button, so the button names it in
    // its description: tabbing Add to Add still hears which one is in the
    // library.
    test("the Add button of a song in the library describes the badge", async () => {
      serve({ songs: [song({ library: "in_library" })], albums: [] });
      renderPage("/find?q=linger");
      expect(await screen.findByRole("button", { name: "Add Linger" })).toHaveAccessibleDescription(
        "In your library",
      );
    });

    test("says so in one line when the library could not be checked", async () => {
      serve({ libraryChecked: false });
      renderPage("/find?q=linger");
      await screen.findByRole("region", { name: "Songs" });
      expect(screen.getByText("Couldn’t check your library.")).toBeInTheDocument();
    });

    test("says nothing about the library when it was checked", async () => {
      serve();
      renderPage("/find?q=linger");
      await screen.findByRole("region", { name: "Songs" });
      expect(screen.queryByText("Couldn’t check your library.")).not.toBeInTheDocument();
    });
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

    // The row's status region names the download it speaks for.
    expect(within(active).getByRole("status")).toHaveTextContent("Linger: Downloading");
    expect(active).toHaveTextContent("Downloading · 42%");
    expect(active).not.toHaveTextContent(/kbps|Opus/);
    expect(within(active).getByRole("progressbar", { name: "Linger progress" })).toHaveAttribute(
      "aria-valuenow",
      "42",
    );

    expect(done).toHaveTextContent("Done · Opus · 140 kbps");
    expect(within(done).queryByRole("progressbar")).not.toBeInTheDocument();
  });

  test("a queued, reading or finishing download shows no bar and no percent", async () => {
    serve({
      jobs: [
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000010", status: "pending", progress: 0 }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000011", status: "fetching_info", progress: 0 }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000012", status: "importing", progress: 100 }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    const [queued, reading, finishing] = await within(downloads).findAllByRole("listitem");
    expect(queued).toHaveTextContent("Queued");
    expect(reading).toHaveTextContent("Reading link");
    expect(finishing).toHaveTextContent("Finishing");
    for (const row of [queued, reading, finishing]) {
      expect(row).not.toHaveTextContent("%");
      expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
    }
  });

  test("a job yubal has not read yet shows its link as text, never as a link", async () => {
    const hostile = "javascript:alert(document.cookie)";
    serve({
      jobs: [
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000004", url: hostile, title: null, artist: null, status: "pending", progress: 0 }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000005", url: "http://example.test/x", title: null, status: "failed" }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000006", url: SONG_LINK, title: null, artist: null, status: "pending", progress: 0 }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000007", url: ALBUM_LINK, title: null, artist: null, status: "pending", progress: 0 }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    // Not http(s): shown whole.
    expect(await within(downloads).findByText(hostile)).toBeInTheDocument();
    // http(s): without the origin, so two link-only rows differ.
    expect(within(downloads).getByText("x")).toBeInTheDocument();
    expect(within(downloads).getByText("watch?v=abc123XYZ_-")).toBeInTheDocument();
    expect(within(downloads).getByText("playlist?list=OLAK5uy_album1")).toBeInTheDocument();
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

    async function advance(ms: number) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    }

    /** Settle every pending request and TanStack's notify tick on the fake
     * clock (no waitFor: it polls on a real timer the fake clock holds). In
     * 1 ms steps, not 0: TanStack batches its notify with `setTimeout(cb, 0)`,
     * and fake-timers due-dates a zero-delay timer created mid-tick at
     * now + 1 ms, so a 0 ms advance never reaches it. Whether the response
     * lands mid-tick is down to timing, which is why 0 ms passed in the file
     * and failed every time alone. */
    async function settle() {
      for (let i = 0; i < 5; i += 1) await advance(1);
    }

    function downloadsStatus() {
      return within(screen.getByRole("region", { name: "Downloads" })).getByRole("status");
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
      await settle();
      expect(served).toBe(1);
      expect(downloadsStatus()).toHaveTextContent("Downloading");

      // The poll is 2 s: just short of it nothing is asked again.
      await advance(1_900);
      expect(served).toBe(1);
      await advance(200);
      await settle();
      expect(served).toBe(2);
      expect(downloadsStatus()).toHaveTextContent("Done");

      // Nothing active any more: a minute passes with no request.
      await advance(60_000);
      expect(served).toBe(2);
    });

    // A read that fails keeps the last list (an active job in it) and shows
    // the error with Retry. The poll stops there: a yubal that is down is not
    // asked again every 2 s.
    test("stops polling once a read fails", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
      let served = 0;
      server.use(
        http.get(SETTINGS, () => HttpResponse.json({ base_url: "http://yubal:8000", configured: true })),
        http.get(JOBS, () => {
          served += 1;
          return served === 1
            ? HttpResponse.json({ jobs: [job({ status: "downloading", progress: 10 })] })
            : new HttpResponse(null, { status: 502 });
        }),
      );
      renderPage();
      await settle();
      expect(served).toBe(1);

      await advance(2_100);
      await settle();
      expect(served).toBe(2);
      expect(
        within(screen.getByRole("region", { name: "Downloads" })).getByRole("alert"),
      ).toHaveTextContent("Couldn’t load downloads.");

      await advance(60_000);
      expect(served).toBe(2);
    });
  });
});
