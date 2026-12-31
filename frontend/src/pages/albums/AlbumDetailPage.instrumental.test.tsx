import { useEffect } from "react";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { Link } from "react-router";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import type { components } from "@/api/schema";
import { AlbumDetailPage } from "@/pages/albums/AlbumDetailPage";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/msw-server";

type AlbumDetail = components["schemas"]["AlbumDetail"];
type Track = components["schemas"]["Track"];
type MarkRequest = components["schemas"]["InstrumentalMarkRequest"];
type LyricsJob = components["schemas"]["LyricsBackfillStatus"];

const ALBUM_URL = `${window.location.origin}/api/albums/7`;
const MARK_URL = `${ALBUM_URL}/lyrics/instrumental`;
const JOB_URL = `${window.location.origin}/api/lyrics/backfill`;

function track(id: number, title: string, overrides: Partial<Track> = {}): Track {
  return {
    id, title, track: id, disc: 1, duration_seconds: 100, artist: "Radiohead",
    mb_trackid: null, has_lyrics: false, instrumental: false, lyrics_file_only: false, ...overrides,
  };
}

function albumOf(tracks: Track[]): AlbumDetail {
  return {
    id: 7, album_artist: "Radiohead", title: "Kid A", year: 2000,
    track_count: tracks.length, genre: null, mb_albumid: null,
    outside_library: null, tracks,
  };
}

const idleJob: LyricsJob = {
  phase: "idle", job_id: null, total: 0, processed: 0, found: 0, instrumental: 0,
  not_found: 0, failed: 0, skipped: 0, current: null, writes_enabled: false,
  error: null, album_id: null, scope_label: "library",
};

/** A track whose lyrics are only a file beside it. */
const FILE_ONLY = { has_lyrics: true, lyrics_file_only: true };

/** What the fake server holds, and every mark it was sent. */
let album: AlbumDetail;
let sent: unknown[];
/** The tracks with a lyrics file beside them, which a mark does not change. */
let withFile: number[];

/** The route's own rule, over the fake album: a named track is passed over for
 * its text only, and a mark hides the file's lyrics until it is taken back. */
function applyMark({ instrumental, track_ids }: MarkRequest) {
  const passedOver = (t: Track) =>
    instrumental && t.has_lyrics && (track_ids === null || !t.lyrics_file_only);
  album = albumOf(
    album.tracks.map((t) => {
      if ((track_ids !== null && !track_ids.includes(t.id)) || passedOver(t)) return t;
      if (!withFile.includes(t.id)) return { ...t, instrumental };
      return { ...t, instrumental, has_lyrics: !instrumental, lyrics_file_only: !instrumental };
    }),
  );
}

function answer() {
  // `changed` is deliberately a number no count on the page has.
  return HttpResponse.json({ album, changed: 99, skipped_with_lyrics: 0 });
}

beforeEach(() => {
  sent = [];
  withFile = [];
  // 1 with lyrics, 2 without, 1 instrumental.
  album = albumOf([
    track(1, "Kid A", { has_lyrics: true }),
    track(2, "Optimistic"),
    track(3, "In Limbo"),
    track(4, "Treefingers", { instrumental: true }),
  ]);
  server.use(
    http.get(ALBUM_URL, () => HttpResponse.json(album)),
    http.get(JOB_URL, () => HttpResponse.json(idleJob)),
    http.post(MARK_URL, async ({ request }) => {
      const body = (await request.json()) as MarkRequest;
      sent.push(body);
      applyMark(body);
      return answer();
    }),
  );
});
afterEach(() => vi.restoreAllMocks());

async function renderAlbum() {
  const user = userEvent.setup();
  renderWithProviders(<AlbumDetailPage />, {
    route: "/albums/7",
    path: "/albums/:albumId",
  });
  await screen.findByRole("heading", { name: "Kid A" });
  return user;
}

const row = (title: string) =>
  within(screen.getByRole("table")).getByText(title).closest("tr") as HTMLElement;
/** The Lyrics cell's button. */
const lyricsButton = (title: string) =>
  within(row(title)).getByRole("button", {
    name: new RegExp(`^((No|Has) lyrics for ${title}|${title} is instrumental)$`),
  });
const moreButton = () => screen.getByRole("button", { name: "More lyrics actions" });
const status = () => screen.getByText(/tracks have lyrics/);

async function pick(user: ReturnType<typeof userEvent.setup>, trigger: HTMLElement, name: RegExp | string) {
  await user.click(trigger);
  await user.click(await screen.findByRole("menuitem", { name }));
}

describe("marking one track", () => {
  test("a gap offers one item, and every count follows the server's answer", async () => {
    const user = await renderAlbum();
    // No refetch can answer from here on: what the page shows is the answer.
    server.use(http.get(ALBUM_URL, () => new Promise<never>(() => {})));

    await user.click(lyricsButton("In Limbo"));
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Mark as instrumental",
    ]);
    await user.click(screen.getByRole("menuitem"));

    expect(await within(row("In Limbo")).findByText("instrumental")).toBeInTheDocument();
    expect(sent).toEqual([{ instrumental: true, track_ids: [3] }]);
    expect(lyricsButton("In Limbo")).toHaveAccessibleName("In Limbo is instrumental");
    expect(within(row("In Limbo")).queryByText("No lyrics")).toBeNull();
    expect(status()).toHaveTextContent("1 of 4 tracks have lyrics · 2 instrumental");
    expect(screen.getByRole("button", { name: "Fetch missing lyrics (1)" })).toBeInTheDocument();
    expect(screen.queryByText(/99/)).toBeNull();
  });

  test("an instrumental track offers the way back", async () => {
    const user = await renderAlbum();
    await pick(user, lyricsButton("Treefingers"), "Not instrumental");

    expect(await within(row("Treefingers")).findByText("No lyrics")).toBeInTheDocument();
    expect(sent).toEqual([{ instrumental: false, track_ids: [4] }]);
    expect(within(row("Treefingers")).queryByText("instrumental")).toBeNull();
    expect(status()).toHaveTextContent(/^1 of 4 tracks have lyrics$/);
  });

  test("a track with lyrics gets no button", async () => {
    await renderAlbum();
    const buttons = within(row("Kid A")).getAllByRole("button");
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual(["Add Kid A to playlist"]);
    expect(within(row("Kid A")).getByText("Has lyrics")).toBeInTheDocument();
  });

  test("a track missing from the library gets no button", async () => {
    server.use(
      http.get(ALBUM_URL, () => HttpResponse.json({ ...album, mb_albumid: "rel-1" })),
      http.get(`${ALBUM_URL}/missing`, () =>
        HttpResponse.json({
          status: "ok", total: 5, present_count: 4, source: "MusicBrainz",
          missing: [
            { index: 5, disc: 1, title: "Idioteque", duration_seconds: 300, mb_trackid: "t5" },
          ],
        }),
      ),
    );
    await renderAlbum();
    await screen.findByText("Idioteque");
    expect(within(row("Idioteque")).queryByRole("button", { hidden: true })).toBeNull();
  });
});

describe("a track whose lyrics are only a file beside it", () => {
  beforeEach(() => {
    withFile = [5];
    album = albumOf([...album.tracks, track(5, "Motion Picture", FILE_ONLY)]);
  });

  test("reads as having lyrics, and offers the one item", async () => {
    const user = await renderAlbum();
    const cell = within(row("Motion Picture")).getAllByRole("cell")[4];
    expect(within(cell).getByText("Has lyrics")).toBeInTheDocument();
    // The same icon as on a track with text, and no dash.
    const icon = within(row("Kid A")).getAllByRole("cell")[4].querySelector("svg") as SVGElement;
    expect(icon).toHaveAttribute("aria-hidden", "true");
    // Its own colour and size: the button is muted, and would draw it at 12px.
    expect(icon).toHaveClass("text-foreground", "size-4");
    const inButton = cell.querySelector("svg") as SVGElement;
    expect(inButton.innerHTML).toBe(icon.innerHTML);
    expect(inButton).toHaveClass("text-foreground", "size-4");
    // One line down the column: the bare icon alone makes room for the arrow.
    expect(icon).toHaveClass("mr-5");
    expect(inButton).not.toHaveClass("mr-5");
    expect(within(cell).queryByText("-")).toBeNull();
    expect(lyricsButton("Motion Picture")).toHaveAccessibleName("Has lyrics for Motion Picture");

    await user.click(lyricsButton("Motion Picture"));
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Mark as instrumental",
    ]);
  });

  test("counts as one with lyrics, and the album-wide actions pass it over", async () => {
    const user = await renderAlbum();
    expect(status()).toHaveTextContent(/^2 of 5 tracks have lyrics · 1 instrumental$/);
    expect(screen.getByRole("button", { name: "Fetch missing lyrics (2)" })).toBeInTheDocument();
    await user.click(moreButton());
    expect(
      await screen.findByRole("menuitem", { name: "Mark all 2 as instrumental" }),
    ).toBeInTheDocument();
  });

  test("can be marked and the mark taken back, on one button that keeps focus", async () => {
    const user = await renderAlbum();
    const button = lyricsButton("Motion Picture");
    button.focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("menuitem", { name: "Mark as instrumental" });
    await user.keyboard("{Enter}");

    expect(await within(row("Motion Picture")).findByText("instrumental")).toBeInTheDocument();
    expect(button).toHaveAccessibleName("Motion Picture is instrumental");
    expect(within(button).getByText("-")).toBeInTheDocument();
    expect(status()).toHaveTextContent(/^1 of 5 tracks have lyrics · 2 instrumental$/);
    await waitFor(() => expect(button).toHaveFocus());

    await user.keyboard("{Enter}");
    await screen.findByRole("menuitem", { name: "Not instrumental" });
    await user.keyboard("{Enter}");

    await waitFor(() => expect(button).toHaveAccessibleName("Has lyrics for Motion Picture"));
    expect(within(row("Motion Picture")).queryByText("instrumental")).toBeNull();
    expect(status()).toHaveTextContent(/^2 of 5 tracks have lyrics · 1 instrumental$/);
    await waitFor(() => expect(button).toHaveFocus());
    expect(sent).toEqual([
      { instrumental: true, track_ids: [5] },
      { instrumental: false, track_ids: [5] },
    ]);
  });
});

describe("marking the whole album", () => {
  test("Mark all counts the gaps and names no track", async () => {
    const user = await renderAlbum();
    await pick(user, moreButton(), "Mark all 2 as instrumental");

    await waitFor(() =>
      expect(status()).toHaveTextContent("1 of 4 tracks have lyrics · 3 instrumental"),
    );
    expect(sent).toEqual([{ instrumental: true, track_ids: null }]);
    expect(screen.queryByRole("button", { name: /fetch missing/i })).toBeNull();
    // The track with lyrics is as it was.
    expect(within(row("Kid A")).queryByText("instrumental")).toBeNull();
  });

  test("Clear says it takes every mark, a fetch's too, and asks nothing", async () => {
    const user = await renderAlbum();
    await pick(
      user,
      moreButton(),
      "Clear instrumental marks Includes marks set by a lyrics fetch",
    );
    await waitFor(() => expect(status()).toHaveTextContent(/^1 of 4 tracks have lyrics$/));
    expect(sent).toEqual([{ instrumental: false, track_ids: null }]);
  });

  test.each([
    ["only gaps", {}, ["Mark 1 track as instrumental"]],
    ["only instrumentals", { instrumental: true }, [/^Clear instrumental marks/]],
  ])("offers only what applies: %s", async (_case, flags, names) => {
    album = albumOf([track(1, "Kid A", { has_lyrics: true }), track(2, "Optimistic", flags)]);
    const user = await renderAlbum();
    await user.click(moreButton());
    const items = await screen.findAllByRole("menuitem");
    expect(items).toHaveLength(names.length);
    names.forEach((name, i) => expect(items[i]).toHaveAccessibleName(name));
  });

  test("is not there when every track has lyrics", async () => {
    album = albumOf([track(1, "Kid A", { has_lyrics: true })]);
    await renderAlbum();
    expect(status()).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More lyrics actions" })).toBeNull();
  });

  test.each([
    ["this album's fetch", 7, 0],
    ["another lyrics job", null, 1],
  ])("is disabled while %s runs", async (_case, albumId, fetchButtons) => {
    server.use(
      http.get(JOB_URL, () =>
        HttpResponse.json({ ...idleJob, phase: "running", total: 9, album_id: albumId }),
      ),
    );
    const user = await renderAlbum();
    await screen.findByText(albumId === 7 ? /Fetching lyrics/ : "another lyrics job is running");
    // This album's fetch has Stop in its place. Asked before the menu opens,
    // which hides every button from the query.
    expect(screen.queryAllByRole("button", { name: /fetch missing/i })).toHaveLength(fetchButtons);
    await user.click(moreButton());
    const items = await screen.findAllByRole("menuitem");
    expect(items).toHaveLength(2);
    for (const item of items) expect(item).toHaveAttribute("aria-disabled", "true");
  });
});

describe("a mark that fails", () => {
  const refuse = (body: Record<string, unknown>, code: number) =>
    server.use(http.post(MARK_URL, () => HttpResponse.json(body, { status: code })));

  test("says why under the track, in a region that was there before", async () => {
    refuse({ detail: "busy" }, 409);
    const user = await renderAlbum();
    const titleCell = within(row("In Limbo")).getAllByRole("cell")[1];
    const region = within(titleCell).getByRole("status");
    expect(region).toBeEmptyDOMElement();

    await user.click(lyricsButton("In Limbo"));
    // An open menu hides the page from a screen reader, except live regions, and
    // a quick answer lands before that is lifted.
    const heading = screen.getByRole("heading", { name: "Kid A", hidden: true });
    expect(heading.closest("[aria-hidden=true]")).not.toBeNull();
    expect(region.closest("[aria-hidden=true]")).toBeNull();
    expect(status().closest("[aria-hidden=true]")).toBeNull();
    await user.click(screen.getByRole("menuitem"));

    await waitFor(() =>
      expect(region).toHaveTextContent(
        "A library operation is in progress. Try again when it finishes.",
      ),
    );
    expect(region).not.toHaveClass("sr-only");
    // Nothing else moved, and no other place says it.
    expect(screen.getAllByText(/library operation is in progress/)).toHaveLength(1);
    expect(lyricsButton("In Limbo")).toHaveAccessibleName("No lyrics for In Limbo");
    expect(status()).toHaveTextContent("1 of 4 tracks have lyrics · 1 instrumental");
  });

  test("shows the server's cause and its recovery line", async () => {
    const message = "Couldn’t change the instrumental mark: disk full";
    const recovery = "Some tracks may have changed. Check the list, then try again.";
    refuse({ detail: { message, recovery } }, 500);
    const user = await renderAlbum();
    await pick(user, lyricsButton("In Limbo"), "Mark as instrumental");
    expect(await within(row("In Limbo")).findByText(message)).toBeInTheDocument();
    expect(within(row("In Limbo")).getByText(recovery)).toBeInTheDocument();
  });

  test("album-wide, says so on the status line and on no track", async () => {
    refuse({ detail: "busy" }, 409);
    const user = await renderAlbum();
    await pick(user, moreButton(), /^Mark all/);
    const message = await screen.findByText(/library operation is in progress/);
    expect(screen.getByRole("table")).not.toContainElement(message);
    expect(message).toHaveAttribute("aria-live", "polite");
  });

  test("the message goes when the next mark is sent", async () => {
    refuse({ detail: "busy" }, 409);
    const user = await renderAlbum();
    await pick(user, lyricsButton("In Limbo"), "Mark as instrumental");
    await screen.findByText(/library operation is in progress/);
    server.use(http.post(MARK_URL, () => answer()));
    await pick(user, lyricsButton("Optimistic"), "Mark as instrumental");
    await waitFor(() =>
      expect(screen.queryByText(/library operation is in progress/)).toBeNull(),
    );
  });
});

describe("while a mark is in flight", () => {
  test("no menu can send a second one, and the button keeps focus", async () => {
    let release = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    server.use(
      http.post(MARK_URL, async ({ request }) => {
        sent.push(await request.json());
        await held;
        applyMark({ instrumental: true, track_ids: [3] });
        return answer();
      }),
    );
    const user = await renderAlbum();
    await pick(user, lyricsButton("In Limbo"), "Mark as instrumental");
    await waitFor(() => expect(sent).toHaveLength(1));
    await waitFor(() => expect(lyricsButton("In Limbo")).toHaveFocus());

    for (const trigger of [() => lyricsButton("Optimistic"), moreButton]) {
      await user.click(trigger());
      for (const item of await screen.findAllByRole("menuitem")) {
        expect(item).toHaveAttribute("aria-disabled", "true");
      }
      await user.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    }

    release();
    expect(await within(row("In Limbo")).findByText("instrumental")).toBeInTheDocument();
    await user.click(lyricsButton("Optimistic"));
    expect(await screen.findByRole("menuitem")).not.toHaveAttribute("aria-disabled");
    expect(sent).toHaveLength(1);
  });

  test.each([
    ["a track's button", () => lyricsButton("In Limbo"), "Mark as instrumental", "2 instrumental"],
    ["the album-wide one", moreButton, "Mark all 2 as instrumental", "3 instrumental"],
  ])("the answer leaves focus alone while %s is still there", async (_case, trigger, item, count) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    server.use(
      http.post(MARK_URL, async ({ request }) => {
        const body = (await request.json()) as MarkRequest;
        await held;
        applyMark(body);
        return answer();
      }),
    );
    const user = await renderAlbum();
    await pick(user, trigger(), item);
    await waitFor(() => expect(trigger()).toHaveFocus());
    // The reader clicks on plain text: nothing holds focus.
    await user.click(screen.getByText("Tracks"));
    expect(document.body).toHaveFocus();

    release();
    await waitFor(() => expect(status()).toHaveTextContent(count));
    expect(trigger()).toBeInTheDocument();
    expect(document.body).toHaveFocus();
  });
});

describe("keyboard", () => {
  test("Enter opens, Escape closes, and focus stays on the button through a mark", async () => {
    const user = await renderAlbum();
    lyricsButton("In Limbo").focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("menuitem")).toHaveFocus();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(lyricsButton("In Limbo")).toHaveFocus());
    expect(sent).toEqual([]);

    await user.keyboard("{Enter}");
    await screen.findByRole("menuitem");
    await user.keyboard("{Enter}");
    await within(row("In Limbo")).findByText("instrumental");
    await waitFor(() => expect(lyricsButton("In Limbo")).toHaveFocus());
  });

  // The server skips a track that has lyrics by now, and the row loses its button.
  test.each([
    ["a dash row", {}],
    ["a row with only a lyrics file", FILE_ONLY],
  ])("focus moves to the Lyrics cell when the answer takes the button away: %s", async (_, start) => {
    album = albumOf(album.tracks.map((t) => (t.id === 3 ? { ...t, ...start } : t)));
    server.use(
      http.post(MARK_URL, () => {
        // Text arrived behind the open page: the server refuses and says so.
        album = albumOf(
          album.tracks.map((t) =>
            t.id === 3 ? { ...t, has_lyrics: true, lyrics_file_only: false } : t,
          ),
        );
        return HttpResponse.json({ album, changed: 0, skipped_with_lyrics: 1 });
      }),
    );
    const user = await renderAlbum();
    lyricsButton("In Limbo").focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("menuitem");
    await user.keyboard("{Enter}");

    const glyph = await within(row("In Limbo")).findByText("Has lyrics");
    await waitFor(() => expect(glyph.closest("td")).toHaveFocus());
    expect(within(row("In Limbo")).queryByText("instrumental")).toBeNull();
  });

  test("focus moves to the status line when the album-wide menu goes away", async () => {
    server.use(
      http.post(MARK_URL, () => {
        album = albumOf(album.tracks.map((t) => ({ ...t, has_lyrics: true, instrumental: false })));
        return answer();
      }),
    );
    const user = await renderAlbum();
    await pick(user, moreButton(), /^Mark all/);
    await screen.findByText("4 of 4 tracks have lyrics");
    await waitFor(() => expect(status().parentElement).toHaveFocus());
  });
});

/** The page with a link to each album, and a way to its query cache. */
async function renderWithLinks() {
  let client: QueryClient | undefined;
  function Harness() {
    const queryClient = useQueryClient();
    useEffect(() => {
      client = queryClient;
    }, [queryClient]);
    return (
      <>
        <Link to="/albums/7">Go to Kid A</Link>
        <Link to="/albums/8">Go to Amnesiac</Link>
        <AlbumDetailPage />
      </>
    );
  }
  const user = userEvent.setup();
  renderWithProviders(<Harness />, { route: "/albums/7", path: "/albums/:albumId" });
  await screen.findByRole("heading", { name: "Kid A" });
  if (client === undefined) throw new Error("the harness did not mount");
  return { user, client };
}

describe("after a mark is answered", () => {
  /** Lyrics turn up for In Limbo by another way, and its button goes. */
  async function lyricsArrive(client: QueryClient) {
    album = albumOf(
      album.tracks.map((t) => (t.id === 3 ? { ...t, has_lyrics: true, instrumental: false } : t)),
    );
    await client.invalidateQueries({ queryKey: ["album", 7] });
    await within(row("In Limbo")).findByText("Has lyrics");
  }

  test("a refused one: a later refetch does not move focus to the cell it was sent from", async () => {
    server.use(http.post(MARK_URL, () => HttpResponse.json({ detail: "busy" }, { status: 409 })));
    const { user, client } = await renderWithLinks();
    await pick(user, lyricsButton("In Limbo"), "Mark as instrumental");
    await screen.findByText(/library operation is in progress/);
    await waitFor(() => expect(lyricsButton("In Limbo")).toHaveFocus());
    // The reader clicks on plain text: nothing holds focus.
    await user.click(screen.getByText("Tracks"));
    expect(document.body).toHaveFocus();

    await lyricsArrive(client);
    expect(document.body).toHaveFocus();
  });

  test("one that went through: a later refetch does not either", async () => {
    const { user, client } = await renderWithLinks();
    await pick(user, lyricsButton("In Limbo"), "Mark as instrumental");
    await within(row("In Limbo")).findByText("instrumental");
    await waitFor(() => expect(lyricsButton("In Limbo")).toHaveFocus());
    await user.click(screen.getByText("Tracks"));
    expect(document.body).toHaveFocus();

    await lyricsArrive(client);
    expect(document.body).toHaveFocus();
  });
});

// Album 7 is cached by the time the reader comes back to it, so no loading
// state comes between the two albums.
describe("moving from one album to another that is already loaded", () => {
  const OTHER_URL = `${window.location.origin}/api/albums/8`;
  const OTHER_MARK_URL = `${OTHER_URL}/lyrics/instrumental`;
  const other: AlbumDetail = {
    ...albumOf([track(81, "Pyramid Song"), track(82, "Hunting Bears")]),
    id: 8,
    title: "Amnesiac",
  };

  beforeEach(() => {
    server.use(http.get(OTHER_URL, () => HttpResponse.json(other)));
  });

  async function openOther() {
    const rendered = await renderWithLinks();
    await rendered.user.click(screen.getByRole("link", { name: "Go to Amnesiac" }));
    await screen.findByRole("heading", { name: "Amnesiac" });
    return rendered;
  }
  async function backToKidA(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("link", { name: "Go to Kid A" }));
    await screen.findByRole("heading", { name: "Kid A" });
  }

  test("leaves a failed mark's message behind", async () => {
    server.use(
      http.post(OTHER_MARK_URL, () => HttpResponse.json({ detail: "busy" }, { status: 409 })),
    );
    const { user } = await openOther();
    await pick(user, moreButton(), /^Mark all/);
    await screen.findByText(/library operation is in progress/);

    await backToKidA(user);
    expect(screen.queryByText(/library operation is in progress/)).toBeNull();
  });

  test("closes the edit and cover panels", async () => {
    const { user } = await openOther();
    for (const name of ["Edit album", "Edit cover"]) {
      await user.click(screen.getByRole("button", { name }));
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-expanded", "true");
    }

    await backToKidA(user);
    for (const name of ["Edit album", "Edit cover"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-expanded", "false");
    }
    expect(screen.getByRole("region", { name: "Tracklist" })).toBeInTheDocument();
  });

  test("keeps a mark that is still running, and its answer, on its own album", async () => {
    let release = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    const marked = { ...other, tracks: other.tracks.map((t) => ({ ...t, instrumental: true })) };
    server.use(
      http.post(OTHER_MARK_URL, async ({ request }) => {
        sent.push(await request.json());
        await held;
        return HttpResponse.json({ album: marked, changed: 2, skipped_with_lyrics: 0 });
      }),
    );
    const { user, client } = await openOther();
    await pick(user, moreButton(), /^Mark all/);
    await waitFor(() => expect(sent).toHaveLength(1));

    await backToKidA(user);
    await user.click(moreButton());
    for (const item of await screen.findAllByRole("menuitem")) {
      expect(item).not.toHaveAttribute("aria-disabled");
    }
    await user.keyboard("{Escape}");

    // No refetch can put a wrong entry right from here on.
    const never = () => new Promise<never>(() => {});
    server.use(http.get(ALBUM_URL, never), http.get(OTHER_URL, never));
    release();
    await waitFor(() => expect(client.getQueryData(["album", 8])).toEqual(marked));
    expect(client.getQueryData(["album", 7])).toEqual(album);
    expect(screen.getByRole("heading", { name: "Kid A" })).toBeInTheDocument();
  });
});

// jsdom runs no animation, so a closed menu leaves at once. Give it one, and a
// closed menu stays up as it does in a browser for the length of its fade.
describe("a menu that is fading out keeps the items it opened with", () => {
  beforeEach(() => {
    const real = window.getComputedStyle.bind(window);
    vi.spyOn(window, "getComputedStyle").mockImplementation((el, pseudo) => {
      const style = real(el, pseudo);
      const { dataset } = el as HTMLElement;
      if (dataset.slot === "dropdown-menu-content") {
        // Read live: Radix keeps the style object it got when the menu opened.
        Object.defineProperty(style, "animationName", {
          get: () => (dataset.state === "closed" ? "exit" : "enter"),
        });
      }
      return style;
    });
  });

  test("so a double-click on a track's item cannot undo itself", async () => {
    const user = await renderAlbum();
    await user.click(lyricsButton("In Limbo"));
    const item = await screen.findByRole("menuitem");
    await user.click(item);
    await screen.findByText("1 of 4 tracks have lyrics · 2 instrumental");

    expect(item.closest("[role=menu]")).toHaveAttribute("data-state", "closed");
    expect(item).toHaveTextContent("Mark as instrumental");
    await waitFor(() => expect(item).not.toHaveAttribute("aria-disabled"));
    fireEvent.click(item);
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1]).toEqual({ instrumental: true, track_ids: [3] });
  });

  test("so Clear does not slide under the pointer after Mark all", async () => {
    const user = await renderAlbum();
    await user.click(moreButton());
    const before = (await screen.findAllByRole("menuitem")).map((i) => i.textContent);
    await user.click(screen.getByRole("menuitem", { name: /^Mark all/ }));
    await screen.findByText("1 of 4 tracks have lyrics · 3 instrumental");
    expect(
      screen.getAllByRole("menuitem", { hidden: true }).map((i) => i.textContent),
    ).toEqual(before);
  });
});

// Class wiring only: jsdom loads no Tailwind, so the hover itself is a browser
// check. A colour on the dash would beat the one it inherits from the button.
test("the dash of a track without lyrics takes its colour from its button", async () => {
  await renderAlbum();
  const button = lyricsButton("In Limbo");
  expect(button).toHaveClass("text-muted-foreground", "hover:text-foreground");
  expect(within(button).getByText("-").className).not.toMatch(/(^|\s)text-/);
});

// Class wiring only: jsdom lays nothing out. The browser holds the widths.
test("the stacked Lyrics column has one minimum width, button or no button", async () => {
  album = albumOf([...album.tracks, track(5, "Motion Picture", FILE_ONLY)]);
  await renderAlbum();
  for (const title of ["Kid A", "Optimistic", "Treefingers", "Motion Picture"]) {
    const cell = within(row(title)).getAllByRole("cell")[4];
    expect(cell).toHaveClass("@max-[28rem]/tracks:min-w-16");
  }
});
