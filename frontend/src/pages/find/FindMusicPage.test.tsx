import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { useLocation, useNavigate } from "react-router";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { components } from "@/api/schema";
import { FindMusicPage } from "@/pages/find/FindMusicPage";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

type Song = components["schemas"]["YoutubeMusicSong"];
type Album = components["schemas"]["YoutubeMusicAlbum"];
type Job = components["schemas"]["YubalJob"];
type AlbumTrack = components["schemas"]["YoutubeMusicAlbumTrack"];
type AlbumTracks = components["schemas"]["YoutubeMusicAlbumTracks"];
type LiveTrack = components["schemas"]["YubalLiveTrack"];

const ORIGIN = window.location.origin;
const SETTINGS = `${ORIGIN}/api/yubal/settings`;
const JOBS = `${ORIGIN}/api/yubal/jobs`;
const SEARCH = `${ORIGIN}/api/find/youtube-music`;
const TRACKS = `${ORIGIN}/api/find/youtube-music/albums/:playlistId/tracks`;

const SONG_LINK = "https://music.youtube.com/watch?v=abc123XYZ_-";
const ALBUM_ID = "OLAK5uy_album1";
const ALBUM_LINK = `https://music.youtube.com/playlist?list=${ALBUM_ID}`;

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
    playlist_id: ALBUM_ID,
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
    playlist_id: ALBUM_ID,
    totals: null,
    live: null,
    ...overrides,
  };
}

function track(overrides: Partial<AlbumTrack> = {}): AlbumTrack {
  return {
    number: 1,
    title: "Fried Rice",
    artists: ["Royel Otis"],
    duration_seconds: 192,
    explicit: false,
    available: true,
    ...overrides,
  };
}

/** Three tracks: 3:12 + 2:58 + 3:25, 9 min 35 s. */
const THREE_TRACKS: AlbumTrack[] = [
  track(),
  track({ number: 2, title: "Sonic Blue", duration_seconds: 178 }),
  track({ number: 3, title: "Heading for the Door", duration_seconds: 205 }),
];

/** The tracks route's answer for `tracks`, the album's length their sum. */
function albumTracks(tracks: AlbumTrack[] = THREE_TRACKS): AlbumTracks {
  return {
    artists: ["Royel Otis"],
    duration_seconds: tracks.reduce((sum, t) => sum + (t.duration_seconds ?? 0), 0),
    tracks,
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
  tracks = albumTracks(),
}: {
  configured?: boolean;
  jobs?: Job[];
  songs?: Song[];
  albums?: Album[];
  libraryChecked?: boolean;
  tracks?: AlbumTracks;
} = {}) {
  const calls = { search: [] as string[], jobs: 0, tracks: [] as string[] };
  server.use(
    http.get(SETTINGS, () =>
      HttpResponse.json({ base_url: configured ? "http://yubal:8000" : "", configured }),
    ),
    http.get(JOBS, () => {
      calls.jobs += 1;
      return HttpResponse.json({ jobs });
    }),
    http.post(SEARCH, async ({ request }) => {
      calls.search.push(((await request.json()) as { q: string }).q);
      return HttpResponse.json({ songs, albums, library_checked: libraryChecked });
    }),
    http.get(TRACKS, ({ params }) => {
      calls.tracks.push(String(params.playlistId));
      return HttpResponse.json(tracks);
    }),
  );
  return calls;
}

function renderPage(route = "/find") {
  return renderWithProviders(<FindMusicPage />, { route, path: "/find" });
}

/** The page plus a Back button: a URL change that does not come from the box.
 * It also prints the address the router is at. */
function PageWithBack() {
  const navigate = useNavigate();
  const location = useLocation();
  return (
    <>
      <FindMusicPage />
      <button type="button" onClick={() => void navigate(-1)}>
        Back
      </button>
      <output aria-label="Address">{location.pathname + location.search}</output>
    </>
  );
}

/** The page plus a record of every router entry it was shown at: one key per
 * navigation, so a test can say that nothing navigated. */
function PageWithEntries({ keys }: Readonly<{ keys: Set<string> }>) {
  keys.add(useLocation().key);
  return <FindMusicPage />;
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
    // The header's line names it; the source switch names it too, pressed.
    expect(screen.getByText("YouTube Music", { selector: "p" })).toBeInTheDocument();
    expect(
      within(screen.getByRole("group", { name: "Source" })).getByRole("button", {
        name: "YouTube Music",
      }),
    ).toHaveAttribute("aria-pressed", "true");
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
      http.post(SEARCH, async () => {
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

    // Typed over the selected query, so the box is never empty on the way.
    const user = userEvent.setup();
    await user.type(box, "royel otis{Enter}", {
      initialSelectionStart: 0,
      initialSelectionEnd: "linger".length,
    });
    await waitFor(() => expect(box).toHaveValue("royel otis"));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(box).toHaveValue("linger"));
  });

  test("emptying the box clears the search at once, with no call, and Back returns to it", async () => {
    const calls = serve();
    renderWithProviders(<PageWithBack />, { route: "/find?q=linger", path: "/find" });
    await screen.findByRole("region", { name: "Songs" });
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });

    const user = userEvent.setup();
    await user.clear(box);
    expect(screen.queryByRole("region", { name: "Songs" })).not.toBeInTheDocument();
    expect(screen.getByText("Find songs and albums to download.")).toBeInTheDocument();
    expect(screen.getByText("YouTube Music", { selector: "p" })).toBeInTheDocument();
    expect(box).toHaveValue("");
    expect(box).toHaveFocus();
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent(/^\/find$/);

    await user.click(screen.getByRole("button", { name: "Back" }));
    await screen.findByRole("region", { name: "Songs" });
    expect(box).toHaveValue("linger");
    expect(calls.search).toEqual(["linger"]);
  });

  test("after clearing the box and searching again, one Back is the search before", async () => {
    serve();
    renderWithProviders(<PageWithBack />, { route: "/find?q=linger", path: "/find" });
    await screen.findByRole("region", { name: "Songs" });
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    const address = screen.getByRole("status", { name: "Address" });

    const user = userEvent.setup();
    await user.clear(box);
    await user.type(box, "royel otis{Enter}");
    await waitFor(() => expect(address).toHaveTextContent("/find?q=royel+otis"));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(address).toHaveTextContent("/find?q=linger"));
    expect(box).toHaveValue("linger");
  });

  test("a box left holding only spaces clears the search too", async () => {
    serve();
    renderPage("/find?q=linger");
    await screen.findByRole("region", { name: "Songs" });
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    fireEvent.change(box, { target: { value: "   " } });
    expect(screen.queryByRole("region", { name: "Songs" })).not.toBeInTheDocument();
    expect(screen.getByText("Find songs and albums to download.")).toBeInTheDocument();
    expect(box).toHaveValue("");
  });

  test("editing the box without emptying it keeps the results on screen", async () => {
    serve();
    renderPage("/find?q=linger");
    await screen.findByRole("region", { name: "Songs" });
    const user = userEvent.setup();
    await user.type(screen.getByRole("searchbox", { name: "Search YouTube Music" }), "{Backspace}");
    expect(screen.getByRole("searchbox", { name: "Search YouTube Music" })).toHaveValue("linge");
    expect(screen.getByRole("region", { name: "Songs" })).toBeInTheDocument();
  });

  test("with no search on screen, typing and emptying the box goes nowhere", async () => {
    serve();
    const keys = new Set<string>();
    renderWithProviders(<PageWithEntries keys={keys} />, { route: "/find", path: "/find" });
    const user = userEvent.setup();
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    await user.type(box, "a{Backspace}");
    expect(box).toHaveValue("");
    expect(keys.size).toBe(1);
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

  // Under the row it speaks for, and never between Tracks and the list it opens.
  test("an album's refused Add line comes before its Tracks line", async () => {
    serve();
    server.use(
      http.post(JOBS, () =>
        HttpResponse.json({ detail: "yubal’s queue is full." }, { status: 502 }),
      ),
    );
    renderPage("/find?q=pratts");
    const albums = await screen.findByRole("region", { name: "Albums" });
    const user = userEvent.setup();
    await user.click(within(albums).getByRole("button", { name: "Tracks on Pratts & Pain" }));
    await user.click(within(albums).getByRole("button", { name: "Add Pratts & Pain" }));
    const alert = await within(albums).findByRole("alert");
    const tracks = within(albums).getByRole("button", { name: "Tracks on Pratts & Pain" });
    expect(alert.compareDocumentPosition(tracks)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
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
    server.use(http.post(SEARCH, () => new HttpResponse(null, { status: 502 })));
    renderPage("/find?q=linger");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search YouTube Music. Try again.",
    );
    expect(screen.queryByText(/502/)).not.toBeInTheDocument();
  });

  test("a search failure with a detail shows that line", async () => {
    serve();
    server.use(
      http.post(SEARCH, () =>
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
    server.use(http.post(SEARCH, () => HttpResponse.error()));
    renderPage("/find?q=linger");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search YouTube Music. Try again.",
    );
    expect(screen.queryByText(/fetch/i)).not.toBeInTheDocument();
  });

  test("a search that failed is sent again when it is searched for again, after another", async () => {
    serve();
    const sent: string[] = [];
    server.use(
      http.post(SEARCH, async ({ request }) => {
        sent.push(((await request.json()) as { q: string }).q);
        return new HttpResponse(null, { status: 502 });
      }),
    );
    const user = userEvent.setup();
    renderPage("/find?q=linger");
    await screen.findByRole("alert");
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    for (const [q, count] of [
      ["zombie", 2],
      ["linger", 3],
    ] as const) {
      await user.clear(box);
      await user.type(box, `${q}{Enter}`);
      await waitFor(() => expect(sent).toHaveLength(count));
      expect(await screen.findByRole("alert")).toBeInTheDocument();
    }
    expect(sent).toEqual(["linger", "zombie", "linger"]);
  });

  test("a search that was answered comes from the cache when it is searched for again, after another", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderPage("/find?q=linger");
    await screen.findByRole("region", { name: "Songs" });
    const box = screen.getByRole("searchbox", { name: "Search YouTube Music" });
    for (const q of ["zombie", "linger"]) {
      await user.clear(box);
      await user.type(box, `${q}{Enter}`);
      await screen.findByRole("region", { name: "Songs" });
    }
    await delay(20);
    expect(calls.search).toEqual(["linger", "zombie"]);
  });

  // U+0085 survives JavaScript's trim, and pydantic strips it, so the route
  // answers with FastAPI's own validation array (measured 2026-12-08). Its
  // `msg` is machine copy; the page shows its own line.
  test("FastAPI's own validation reply shows the fallback line, not its machine copy", async () => {
    serve();
    server.use(
      http.post(SEARCH, () =>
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

  // yubal's codec is its text: a name every object inherits is still only a
  // codec nobody renamed.
  test("a codec the page does not rename shows as yubal reported it, even an object's own names", async () => {
    const codecs = ["constructor", "toString", "__proto__", "FLAC"];
    serve({
      jobs: codecs.map((codec, i) =>
        job({ id: `8f8a3c2e-1111-4a4a-9b9b-00000000005${i}`, audio_codec: codec }),
      ),
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    const rows = await within(downloads).findAllByRole("listitem");
    rows.forEach((row, i) => {
      expect(row).toHaveTextContent(`Done · ${codecs[i]} · 140 kbps`);
    });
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

describe("An album's tracks", () => {
  /** The panel a Tracks button opens, by its own `aria-controls`. */
  function panelOf(button: HTMLElement): HTMLElement {
    const id = button.getAttribute("aria-controls");
    const panel = id === null ? null : document.getElementById(id);
    if (panel === null) throw new Error("the Tracks button controls nothing");
    return panel;
  }

  /** The words in each track's mark slot, in album order ("" for a slot with
   * no mark); an empty array when the list has no mark slots at all. */
  function markWords(panel: HTMLElement): string[] {
    return Array.from(panel.querySelectorAll("[data-slot='track-mark']"), (el) => el.textContent);
  }

  async function downloadRow() {
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    return within(downloads).findByRole("listitem");
  }

  test("an album result opens its tracks on demand, reads them once, and keeps focus on Tracks", async () => {
    const calls = serve();
    renderPage("/find?q=pratts");
    const albums = await screen.findByRole("region", { name: "Albums" });
    const button = within(albums).getByRole("button", { name: "Tracks on Pratts & Pain" });
    const panel = panelOf(button);
    // Closed by default, and nothing read for a row nobody opened.
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(panel).not.toBeVisible();
    expect(calls.tracks).toEqual([]);

    const user = userEvent.setup();
    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(button).toHaveFocus();
    const rows = await within(panel).findAllByRole("listitem");
    expect(calls.tracks).toEqual([ALBUM_ID]);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText("1")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Fried Rice")).toBeInTheDocument();
    expect(within(rows[0]).getByText("3:12")).toBeInTheDocument();
    // Its count and length close the list.
    expect(within(panel).getByText("3 tracks · 9m")).toBeInTheDocument();
    // A search result has no marks: nothing is downloading.
    expect(markWords(panel)).toEqual([]);

    // Closed and opened again: there at once, and not read again.
    await user.click(button);
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(panel).not.toBeVisible();
    await user.keyboard("{Enter}");
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(within(panel).getByText("Fried Rice")).toBeInTheDocument();
    await delay(20);
    expect(calls.tracks).toEqual([ALBUM_ID]);
  });

  test("a song has no Tracks", async () => {
    serve();
    renderPage("/find?q=linger");
    const songs = await screen.findByRole("region", { name: "Songs" });
    expect(within(songs).queryByRole("button", { name: /^Tracks/ })).not.toBeInTheDocument();
  });

  // "Tracks" leads the line the library badge already had, so the badge is
  // still Add's description and nothing but the badge.
  test("an album's Tracks shares the badge's line, and Add still describes only the badge", async () => {
    serve({ songs: [], albums: [album({ library: "other_version" })] });
    renderPage("/find?q=pratts");
    const albums = await screen.findByRole("region", { name: "Albums" });
    const button = within(albums).getByRole("button", { name: "Tracks on Pratts & Pain" });
    expect(button.parentElement).toHaveTextContent(/^TracksOther version in library$/);
    expect(within(albums).getByRole("button", { name: "Add Pratts & Pain" })).toHaveAccessibleDescription(
      "Other version in library",
    );
  });

  test("a track shows its own artists only when they are not the album's, its explicit mark, and when it is unavailable", async () => {
    serve({
      tracks: albumTracks([
        track(),
        track({ number: 2, title: "Foam", artists: ["Royel Otis", "Kevin Parker"], explicit: true }),
        track({ number: null, title: "Gone", available: false }),
        track({
          number: null,
          title: "Also Gone",
          artists: ["Royel Otis", "Kevin Parker"],
          available: false,
        }),
      ]),
    });
    renderPage("/find?q=pratts");
    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const [same, own, gone, goneOwn] = await within(panelOf(button)).findAllByRole("listitem");

    expect(within(same).queryByText("Royel Otis")).not.toBeInTheDocument();
    expect(within(own).getByText("Royel Otis, Kevin Parker")).toBeInTheDocument();
    expect(within(own).getByText("Explicit")).toHaveClass("sr-only");
    expect(within(same).queryByText("Explicit")).not.toBeInTheDocument();
    // Greyed out by YouTube Music: in words, muted, and with no number. The
    // word is on the second line, so the title's own line is the title's
    // alone, as any other track's is.
    expect(within(gone).getByText("Unavailable")).toBeInTheDocument();
    expect(within(gone).getByText("Gone")).toHaveClass("text-muted-foreground");
    expect(within(gone).getByText("Gone").parentElement).toHaveTextContent(/^Gone$/);
    expect(within(gone).getByText("-")).toBeInTheDocument();
    expect(within(same).queryByText("Unavailable")).not.toBeInTheDocument();
    // With its own artists as well, both share that line, "Unavailable" first.
    expect(within(goneOwn).getByText("Also Gone").parentElement).toHaveTextContent(/^Also Gone$/);
    expect(within(goneOwn).getByText(/^Unavailable/).textContent).toBe(
      "Unavailable ·\u00a0Royel Otis, Kevin Parker",
    );
  });

  test("a failed read shows the server's one line, and Retry reads it again", async () => {
    const calls = serve();
    let reads = 0;
    server.use(
      http.get(TRACKS, () => {
        reads += 1;
        return reads === 1
          ? HttpResponse.json(
              { detail: "Couldn’t find this album on YouTube Music." },
              { status: 404 },
            )
          : HttpResponse.json(albumTracks());
      }),
    );
    renderPage("/find?q=pratts");
    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    expect(await within(panel).findByRole("alert")).toHaveTextContent(
      /^Couldn’t find this album on YouTube Music\.Retry$/,
    );
    await user.click(within(panel).getByRole("button", { name: "Retry" }));
    expect(await within(panel).findByText("Fried Rice")).toBeInTheDocument();
    expect(within(panel).queryByRole("alert")).not.toBeInTheDocument();
    expect(reads).toBe(2);
    expect(calls.tracks).toEqual([]);
  });

  test("a bodyless failure shows the page's own line, never a status", async () => {
    serve();
    server.use(http.get(TRACKS, () => new HttpResponse(null, { status: 502 })));
    renderPage("/find?q=pratts");
    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    expect(await within(panelOf(button)).findByRole("alert")).toHaveTextContent(
      /^Couldn’t load the tracks\.Retry$/,
    );
  });

  test("an album YouTube Music lists no tracks for says so, in the list's own small line", async () => {
    serve({ tracks: albumTracks([]) });
    renderPage("/find?q=pratts");
    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const line = await within(panelOf(button)).findByText("YouTube Music lists no tracks.");
    // The closing line's size; its inset needs the panel's container round it.
    expect(line).toHaveClass("text-xs", "pl-13");
    expect(line.parentElement).toHaveClass("@container/tracks");
  });

  test("only an album download has Tracks; a single track's video id is never sent to the route", async () => {
    const calls = serve({
      jobs: [
        job(),
        job({
          id: "8f8a3c2e-1111-4a4a-9b9b-000000000020",
          url: SONG_LINK,
          title: "Linger",
          kind: "track",
          playlist_id: "abc123XYZ_-",
        }),
        job({
          id: "8f8a3c2e-1111-4a4a-9b9b-000000000021",
          url: "https://music.youtube.com/playlist?list=PLmix",
          title: "Mix",
          kind: "playlist",
          playlist_id: "PLmix",
        }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    await within(downloads).findAllByRole("listitem");
    const buttons = within(downloads).getAllByRole("button", { name: /^Tracks on/ });
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual(["Tracks on Pratts & Pain"]);
    await delay(20);
    expect(calls.tracks).toEqual([]);
  });

  // yubal calls a download an `album` by its content: a playlist that holds
  // exactly one whole album is one, with its `PL…` id, which the tracks route
  // (album ids only, `OLAK5uy_…`) would refuse every time.
  test("an album download whose id is not an album's has no Tracks", async () => {
    serve({
      jobs: [
        job({
          url: "https://music.youtube.com/playlist?list=PLwholealbum",
          kind: "album",
          playlist_id: "PLwholealbum",
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    expect(within(row).queryByRole("button", { name: /^Tracks on/ })).not.toBeInTheDocument();
  });

  const SIX_TRACKS = ["Fried Rice", "Sonic Blue", "Heading for the Door", "Foam", "Sofa King", "Oysters"].map(
    (title, i) => track({ number: i + 1, title }),
  );

  /** An album download whose list shows all five marks, then one track with none. */
  function fiveMarksJob(): Job {
    return job({
      status: "downloading",
      progress: 50,
      live: {
        total: 6,
        tracks: [
          { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" },
          { title: "Sonic Blue", artist: "Royel Otis", outcome: "already_there" },
          { title: "Heading for the Door", artist: "Royel Otis", outcome: "failed" },
          { title: "Foam", artist: "Royel Otis", outcome: null },
        ],
      },
    });
  }

  test("while yubal works on an album, the row says which track, and the list marks each one", async () => {
    serve({ tracks: albumTracks(SIX_TRACKS), jobs: [fiveMarksJob()] });
    renderPage();
    const row = await downloadRow();
    // Without opening anything. Not in the status region: the status word is
    // the one thing the row announces.
    expect(within(row).getByText("Track 4 of 6")).toBeInTheDocument();
    expect(within(row).getByRole("status")).toHaveTextContent(/^Pratts & Pain: Downloading$/);

    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Oysters");
    expect(markWords(panel)).toEqual([
      "Downloaded",
      "Already there",
      "Failed",
      "Downloading",
      "Up next",
      "",
    ]);
  });

  // On a phone's panel a mark is a glyph; the word stays as its
  // accessible text and its tooltip. jsdom has no container queries, so the
  // classes that make the switch are pinned here, and the browser measured it.
  test("each mark has a glyph of its own shape, its word as accessible text, and the word as tooltip", async () => {
    serve({ tracks: albumTracks(SIX_TRACKS), jobs: [fiveMarksJob()] });
    renderPage();
    const row = await downloadRow();
    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Oysters");

    const slots = Array.from(panel.querySelectorAll<HTMLElement>("[data-slot='track-mark']"));
    const words = ["Downloaded", "Already there", "Failed", "Downloading", "Up next"];
    const shapes = new Set<string>();
    words.forEach((word, i) => {
      const slot = slots[i];
      const glyph = slot.querySelector("svg");
      if (glyph === null) throw new Error(`no glyph for ${word}`);
      shapes.add(glyph.innerHTML);
      // The glyph is hidden from the tree, with its word as the tooltip...
      const wrapper = glyph.parentElement;
      expect(wrapper).toHaveAttribute("aria-hidden", "true");
      expect(wrapper).toHaveAttribute("title", word);
      expect(wrapper).toHaveClass("@min-[21rem]/tracks:hidden");
      // ...and the word beside it is what is read: hidden visually only on
      // a phone's panel, seen from 21rem up.
      const text = within(slot).getByText(word);
      expect(text).toHaveClass("sr-only", "@min-[21rem]/tracks:not-sr-only");
      expect(text.closest("[aria-hidden]")).toBeNull();
    });
    // Five marks, five different shapes, not five colours of one.
    expect(shapes.size).toBe(5);
    expect(slots[3].querySelector("svg")).toHaveClass("animate-spin");
    // The sixth track has no mark, and its slot is still there, empty.
    expect(slots[5]).toBeEmptyDOMElement();
  });

  // yubal v0.10.0 moves a job to `downloading` only once track 1 has ended:
  // while it downloads track 1, the job says `fetching_info`.
  test("yubal still on its first track says fetching_info; the row reads Downloading, with the bar, the track and the marks", async () => {
    serve({
      jobs: [
        job({
          status: "fetching_info",
          progress: 5,
          live: { total: 3, tracks: [{ title: "Fried Rice", artist: "Royel Otis", outcome: null }] },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    expect(within(row).getByRole("status")).toHaveTextContent(/^Pratts & Pain: Downloading$/);
    expect(row).toHaveTextContent("Downloading · 5%");
    expect(within(row).getByRole("progressbar", { name: "Pratts & Pain progress" })).toHaveAttribute(
      "aria-valuenow",
      "5",
    );
    expect(within(row).getByText("Track 1 of 3")).toBeInTheDocument();

    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Fried Rice");
    expect(markWords(panel)).toEqual(["Downloading", "Up next", ""]);
  });

  test("a fetching_info job with no track started still reads Reading link, with no bar", async () => {
    serve({
      jobs: [
        job({ status: "fetching_info", progress: 0, live: null }),
        job({
          id: "8f8a3c2e-1111-4a4a-9b9b-000000000040",
          title: "Sofa King",
          status: "fetching_info",
          progress: 0,
          live: { total: 3, tracks: [] },
        }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    const rows = await within(downloads).findAllByRole("listitem");
    expect(rows.map((row) => within(row).getByRole("status").textContent)).toEqual([
      "Pratts & Pain: Reading link",
      "Sofa King: Reading link",
    ]);
    expect(within(downloads).queryByRole("progressbar")).not.toBeInTheDocument();
    expect(downloads).not.toHaveTextContent("%");
  });

  // yubal's log has no job id: just after Add, a link yubal downloaded before
  // shows that run's tracks, every one ended, until yubal logs the new run.
  // yubal is on no track, so it is still reading the link.
  test("a fetching_info job whose live tracks have all ended reads Reading link, with no bar and no track", async () => {
    serve({
      jobs: [
        job({
          status: "fetching_info",
          progress: 0,
          live: {
            total: 2,
            tracks: [
              { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" },
              { title: "Sonic Blue", artist: "Royel Otis", outcome: "already_there" },
            ],
          },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    expect(within(row).getByRole("status")).toHaveTextContent(/^Pratts & Pain: Reading link$/);
    expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
    expect(within(row).queryByText(/^Track \d+ of \d+$/)).not.toBeInTheDocument();
    expect(row).not.toHaveTextContent("%");
  });

  test("a one-song download yubal is on reads Downloading, not Reading link", async () => {
    serve({
      jobs: [
        job({
          url: SONG_LINK,
          title: "Linger",
          kind: "track",
          playlist_id: "abc123XYZ_-",
          status: "fetching_info",
          // yubal's reading phase ends at 10: a fetching_info job never
          // reports more.
          progress: 10,
          live: { total: 1, tracks: [{ title: "Linger", artist: "Royel Otis", outcome: null }] },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    expect(row).toHaveTextContent(/^LingerRoyel Otis·Linger: Downloading · 10%$/);
  });

  test("a list keeps its marks while yubal finishes, with nothing up next; a failed or cancelled one has none", async () => {
    const live = {
      total: 3,
      tracks: [
        { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" as const },
        { title: "Sonic Blue", artist: "Royel Otis", outcome: "downloaded" as const },
      ],
    };
    serve({
      jobs: [
        job({ status: "importing", live }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000041", status: "failed", live }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000042", status: "cancelled", live }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    await within(downloads).findAllByRole("listitem");
    const user = userEvent.setup();
    const [finishing, failed, cancelled] = within(downloads).getAllByRole("button", {
      name: "Tracks on Pratts & Pain",
    });
    for (const button of [finishing, failed, cancelled]) await user.click(button);
    await within(panelOf(cancelled)).findByText("Fried Rice");
    expect(markWords(panelOf(finishing))).toEqual(["Downloaded", "Downloaded", ""]);
    expect(markWords(panelOf(failed))).toEqual([]);
    expect(markWords(panelOf(cancelled))).toEqual([]);
  });

  test("a single-track download says nothing about which track", async () => {
    serve({
      jobs: [
        job({
          url: SONG_LINK,
          title: "Linger",
          kind: "track",
          playlist_id: "abc123XYZ_-",
          status: "downloading",
          progress: 50,
          live: { total: 1, tracks: [{ title: "Linger", artist: "Royel Otis", outcome: null }] },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    // The row's whole text: title, artist, status, percent, and nothing more.
    expect(row).toHaveTextContent(/^LingerRoyel Otis·Linger: Downloading · 50%$/);
  });

  // The log could not be read on this poll: no marks, and each row keeps the
  // slot a mark would take, so nothing moves when the next poll brings them.
  test("with live unreadable, an active album's list shows no marks and keeps their space", async () => {
    serve({ jobs: [job({ status: "downloading", progress: 50, live: null })] });
    renderPage();
    const row = await downloadRow();
    expect(within(row).queryByText(/^Track \d+ of \d+$/)).not.toBeInTheDocument();
    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Fried Rice");
    expect(markWords(panel)).toEqual(["", "", ""]);
    expect(within(panel).getByText("3 tracks · 9m")).toBeInTheDocument();
  });

  test("a finished download shows yubal's totals in words, and its list has no marks", async () => {
    serve({
      jobs: [
        job({
          totals: { downloaded: 8, already_there: 2, skipped: 0, failed: 1 },
          // `live` still there, with nothing failed: a finished download keeps
          // only "Failed" marks, so this one has none.
          live: {
            total: 3,
            tracks: [{ title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" }],
          },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    // getByText folds no-break spaces into spaces; the exact characters are
    // the line's own: a count keeps its words, and only a middot breaks.
    expect(within(row).getByText("8 downloaded · 2 already there · 1 failed").textContent).toBe(
      "8\u00a0downloaded ·\u00a02\u00a0already\u00a0there ·\u00a01\u00a0failed",
    );
    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Fried Rice");
    expect(markWords(panel)).toEqual([]);
    expect(panel).not.toHaveTextContent("Downloaded");
  });

  test("a finished download keeps Failed on the tracks that failed, and no other mark", async () => {
    serve({
      tracks: albumTracks(SIX_TRACKS),
      jobs: [
        job({
          totals: { downloaded: 1, already_there: 1, skipped: 0, failed: 2 },
          // Four of six started: an active download would have one up next.
          live: {
            total: 6,
            tracks: [
              { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" },
              { title: "Sonic Blue", artist: "Royel Otis", outcome: "failed" },
              { title: "Heading for the Door", artist: "Royel Otis", outcome: "already_there" },
              { title: "Foam", artist: "Royel Otis", outcome: "failed" },
            ],
          },
        }),
      ],
    });
    renderPage();
    const row = await downloadRow();
    // The row is a finished one's, as without `live`.
    expect(within(row).getByRole("status")).toHaveTextContent(/^Pratts & Pain: Done$/);
    expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
    expect(within(row).queryByText(/^Track \d+ of \d+$/)).not.toBeInTheDocument();
    expect(within(row).getByText("1 downloaded · 1 already there · 2 failed")).toBeInTheDocument();

    const user = userEvent.setup();
    const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
    await user.click(button);
    const panel = panelOf(button);
    await within(panel).findByText("Oysters");
    // A finished list gets no more marks, so only the failed rows have a slot
    // and the other titles keep the full width.
    expect(markWords(panel)).toEqual(["Failed", "Failed"]);
    const slots = panel.querySelectorAll<HTMLElement>("[data-slot='track-mark']");
    expect(slots[0].closest("li")).toHaveTextContent("Sonic Blue");
    expect(slots[1].closest("li")).toHaveTextContent("Foam");
    // The active list's Failed mark: its glyph, its word read, its colour.
    const slot = slots[0];
    expect(slot).toHaveClass("text-destructive");
    expect(slot.querySelector("[aria-hidden='true']")).toHaveAttribute("title", "Failed");
    expect(within(slot).getByText("Failed")).toHaveClass("sr-only", "@min-[21rem]/tracks:not-sr-only");
  });

  test("a finished download with nothing failed, or no live, has no marks", async () => {
    serve({
      jobs: [
        job({
          live: {
            total: 3,
            tracks: [
              { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" },
              { title: "Sonic Blue", artist: "Royel Otis", outcome: "already_there" },
              { title: "Kool Aid", artist: "Royel Otis", outcome: "downloaded" },
            ],
          },
        }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000043", live: null }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    await within(downloads).findAllByRole("listitem");
    const user = userEvent.setup();
    const buttons = within(downloads).getAllByRole("button", { name: "Tracks on Pratts & Pain" });
    for (const button of buttons) await user.click(button);
    for (const button of buttons) {
      const panel = panelOf(button);
      await within(panel).findByText("Fried Rice");
      expect(markWords(panel)).toEqual([]);
    }
  });

  test("a failed or cancelled download has no marks, not even Failed", async () => {
    const live = {
      total: 3,
      tracks: [
        { title: "Fried Rice", artist: "Royel Otis", outcome: "failed" as const },
        { title: "Sonic Blue", artist: "Royel Otis", outcome: "downloaded" as const },
      ],
    };
    serve({
      jobs: [
        job({ status: "failed", live }),
        job({ id: "8f8a3c2e-1111-4a4a-9b9b-000000000044", status: "cancelled", live }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    await within(downloads).findAllByRole("listitem");
    const user = userEvent.setup();
    const buttons = within(downloads).getAllByRole("button", { name: "Tracks on Pratts & Pain" });
    for (const button of buttons) await user.click(button);
    for (const button of buttons) {
      const panel = panelOf(button);
      await within(panel).findByText("Fried Rice");
      expect(markWords(panel)).toEqual([]);
    }
  });

  test("a finished song says \"1 already there\", and never a lone \"1 downloaded\"", async () => {
    serve({
      jobs: [
        job({
          title: "Linger",
          kind: "track",
          playlist_id: "abc123XYZ_-",
          totals: { downloaded: 1, already_there: 0, skipped: 0, failed: 0 },
        }),
        job({
          id: "8f8a3c2e-1111-4a4a-9b9b-000000000030",
          title: "Kool Aid",
          kind: "track",
          playlist_id: "def456",
          totals: { downloaded: 0, already_there: 1, skipped: 0, failed: 0 },
        }),
      ],
    });
    renderPage();
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    const [fresh, had] = await within(downloads).findAllByRole("listitem");
    expect(fresh).not.toHaveTextContent("downloaded");
    expect(within(had).getByText("1 already there").textContent).toBe("1\u00a0already\u00a0there");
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

    // See the Downloads polling tests: 1 ms steps reach TanStack's notify.
    async function settle() {
      for (let i = 0; i < 5; i += 1) await advance(1);
    }

    test("a poll moves the marks without closing the list, moving focus, or announcing", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
      let served = 0;
      let trackReads = 0;
      const first: LiveTrack = { title: "Fried Rice", artist: "Royel Otis", outcome: null };
      server.use(
        http.get(SETTINGS, () => HttpResponse.json({ base_url: "http://yubal:8000", configured: true })),
        http.get(JOBS, () => {
          served += 1;
          const tracks: LiveTrack[] =
            served === 1
              ? [first]
              : [
                  { ...first, outcome: "downloaded" },
                  { title: "Sonic Blue", artist: "Royel Otis", outcome: null },
                ];
          return HttpResponse.json({
            jobs: [job({ status: "downloading", progress: 30, live: { total: 3, tracks } })],
          });
        }),
        http.get(TRACKS, () => {
          trackReads += 1;
          return HttpResponse.json(albumTracks());
        }),
      );
      renderPage();
      await settle();
      const row = within(screen.getByRole("region", { name: "Downloads" })).getByRole("listitem");
      const button = within(row).getByRole("button", { name: "Tracks on Pratts & Pain" });
      // fireEvent, not userEvent: userEvent waits on the timers this test holds.
      act(() => button.focus());
      fireEvent.click(button);
      await settle();
      const panel = panelOf(button);
      expect(markWords(panel)).toEqual(["Downloading", "Up next", ""]);
      expect(within(row).getByText("Track 1 of 3")).toBeInTheDocument();

      await advance(2_100);
      await settle();
      expect(served).toBe(2);
      expect(markWords(panel)).toEqual(["Downloaded", "Downloading", "Up next"]);
      expect(within(row).getByText("Track 2 of 3")).toBeInTheDocument();
      // Still open, still the focus, and the list was not read again.
      expect(button).toHaveAttribute("aria-expanded", "true");
      expect(panel).toBeVisible();
      expect(button).toHaveFocus();
      expect(trackReads).toBe(1);
      // Nothing in the list is a live region: the status word is the row's
      // one announcement.
      expect(within(panel).queryByRole("status")).not.toBeInTheDocument();
      expect(within(panel).queryByRole("alert")).not.toBeInTheDocument();
      expect(panel.querySelector("[aria-live]")).toBeNull();
    });

    /** Serve `pages` of jobs in turn (the last one again after that), with
     * yubal set up and the default tracks. */
    function servePolls(pages: Job[][]) {
      let served = 0;
      server.use(
        http.get(SETTINGS, () => HttpResponse.json({ base_url: "http://yubal:8000", configured: true })),
        http.get(JOBS, () => {
          served += 1;
          return HttpResponse.json({ jobs: pages[Math.min(served, pages.length) - 1] });
        }),
        http.get(TRACKS, () => HttpResponse.json(albumTracks())),
      );
      return () => served;
    }

    // yubal's own fetching_info → downloading (once track 1 ends) changes
    // nothing on screen, so the status region must not speak again.
    test("Downloading is announced once, not again when yubal itself moves from fetching_info to downloading", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
      const fried: LiveTrack = { title: "Fried Rice", artist: "Royel Otis", outcome: null };
      const served = servePolls([
        [job({ status: "fetching_info", progress: 5, live: { total: 3, tracks: [fried] } })],
        [
          job({
            status: "downloading",
            progress: 40,
            live: {
              total: 3,
              tracks: [
                { ...fried, outcome: "downloaded" },
                { title: "Sonic Blue", artist: "Royel Otis", outcome: null },
              ],
            },
          }),
        ],
      ]);
      renderPage();
      await settle();
      const row = within(screen.getByRole("region", { name: "Downloads" })).getByRole("listitem");
      const status = within(row).getByRole("status");
      expect(status).toHaveTextContent(/^Pratts & Pain: Downloading$/);

      const changes: MutationRecord[] = [];
      const observer = new MutationObserver((records) => changes.push(...records));
      observer.observe(status, { childList: true, characterData: true, subtree: true });
      await advance(2_100);
      await settle();
      observer.disconnect();

      expect(served()).toBe(2);
      // The poll did land: the track line moved on.
      expect(within(row).getByText("Track 2 of 3")).toBeInTheDocument();
      // The live region did not change at all, so nothing was announced again.
      expect(changes).toEqual([]);
      expect(status).toHaveTextContent(/^Pratts & Pain: Downloading$/);
    });

    // A spinner remounted every 2 s restarts its turn: a visible stutter.
    test("a poll keeps the spinner of the track yubal is still on, not a new one", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
      const live = {
        total: 3,
        tracks: [
          { title: "Fried Rice", artist: "Royel Otis", outcome: "downloaded" as const },
          { title: "Sonic Blue", artist: "Royel Otis", outcome: null },
        ],
      };
      const served = servePolls([
        [job({ status: "downloading", progress: 40, live })],
        [job({ status: "downloading", progress: 55, live })],
      ]);
      renderPage();
      await settle();
      const row = within(screen.getByRole("region", { name: "Downloads" })).getByRole("listitem");
      fireEvent.click(within(row).getByRole("button", { name: "Tracks on Pratts & Pain" }));
      await settle();
      const spinner = row.querySelector("[data-slot='track-mark'] svg.animate-spin");
      expect(spinner).not.toBeNull();

      await advance(2_100);
      await settle();
      expect(served()).toBe(2);
      expect(row).toHaveTextContent("Downloading · 55%");
      expect(row.querySelector("[data-slot='track-mark'] svg.animate-spin")).toBe(spinner);
    });
  });
});
