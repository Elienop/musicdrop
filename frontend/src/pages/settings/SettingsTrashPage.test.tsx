import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import type { TrashedAlbum } from "@/api/useTrash";
import { formatTimestamp } from "@/lib/format";
import { SettingsTrashPage } from "@/pages/settings/SettingsTrashPage";
import { server } from "@/test/msw-server";

const TRASH_URL = `${window.location.origin}/api/trash`;
const RESTORE_URL = `${window.location.origin}/api/trash/restore`;
const ALL_URL = `${window.location.origin}/api/trash/all`;

// Typed, not a bare object literal: `restore_mode` and friends are REQUIRED on
// the wire contract, so an untyped fixture would let the page render an
// undefined mode and every assertion below would still pass.
const album: TrashedAlbum = {
  folder: "2 Brothers - Dreams",
  album_artist: "2 Brothers",
  album: "Dreams",
  year: 1994,
  track_count: 2,
  format: "FLAC",
  restore_mode: "move_back",
  restore_note: null,
  origin: "/music/2 Brothers/Dreams",
  trashed_at: null,
};

/** The backend writes three distinct why-sentences for an IMPORT row
 * (`_NO_RECORD_NOTE` / `_MOVED_ITEMS_NOTE` / `_OUTSIDE_LIBRARY_NOTE`), a
 * fourth for the `refused` mode (`REFUSED_NOTE` below) and a fifth for
 * `by_hand` (`MOVED_ASIDE_NOTE`) — five sentences out of
 * `trash_manage._restore_fields`, of which this file's fixtures carry three.
 * The page must render whatever arrives, so the tests
 * carry one VERBATIM rather than a shape — a component that ignored
 * `restore_note` and printed its own copy would pass a shape assertion and
 * fail this one.
 *
 * It is NOT a contract — it is a hand-kept COPY of a runtime string that never
 * crosses the OpenAPI schema, so nothing across the boundary can check it, and
 * it has gone stale before with nothing here red, because the fixture defines
 * its own input. Refresh it by hand whenever `trash_manage._NO_RECORD_NOTE`
 * changes. */
const NO_RECORD_NOTE =
  "Origin unknown. Re-imported under your naming rules.";

/** The other arm. Shared, because several tests need to assert that the two
 * arms differ — an assertion one fixture cannot make on its own. */
const importedAlbum: TrashedAlbum = {
  folder: "Old Band - Demos",
  album_artist: "Old Band",
  album: "Demos",
  year: 1999,
  track_count: 4,
  format: "MP3",
  restore_mode: "import",
  restore_note: NO_RECORD_NOTE,
  origin: "/old-library/Old Band/Demos",
  trashed_at: null,
};

/** The third arm, and the only one that takes a control away. Verbatim from
 * `trash_manage._SYMLINKED_ENTRY_NOTE` for the same reason the import note is:
 * a page that ignored `restore_note` and printed its own copy would satisfy a
 * shape assertion. Same caveat too: this is a hand-kept COPY, not a contract.
 * The assertions around it compare the page with THIS string, so they keep
 * passing while it drifts from the backend — and they did, for a whole slice.
 * Refresh it by hand whenever `trash_manage._SYMLINKED_ENTRY_NOTE` changes; the
 * comment beside that string asks for the same thing from the other side.
 *
 * The rest of the shape is not decoration. Every symlinked entry MusicDrop
 * itself creates is an album's own FOLDER, which reaches the listing through
 * `_audio_free_entries` (os.walk does not follow the link, so it produces no
 * audio group) and therefore arrives with track_count 0 and null
 * artist/album/format/origin. This fixture is that row.
 *
 * It is not the only refused row the backend CAN send — a top-level link to a
 * media file is walked as a file and lists refused with real tags and a track
 * count (measured: ('linked.flac', 'refused', 1)). MusicDrop's own trashing
 * moves a FOLDER — `trash._album_root`, or the container it makes for a shared
 * one — so it does not produce that row. Neither gets the no-tags line —
 * `noTracks` is false for a refused row whatever its track count — but they do
 * not render alike: the META line above it reads `track_count`, so the same
 * fixture with track_count 1 / format FLAC renders "1 track · FLAC" where this
 * one falls back to its folder name (measured, on the same "Can't be restored."
 * arm and with no tags hint either way). So the fixture stays the shape the app
 * produces, and what that costs is one line — a meta line with tags on a
 * REFUSED row; `album` and `importedAlbum` render that line with tags here. */
const REFUSED_NOTE =
  "A link; its files were never moved. Empty all removes the link, not its files.";

/** The fifth arm: loose files MusicDrop moved aside to replace them — a
 * portrait `Reset to auto` removed, or art a `Save art to library` run
 * overwrote. Verbatim from `trash_manage._MOVED_ASIDE_NOTE` and, like the two
 * notes above, a hand-kept COPY that no schema can check: refresh it by hand
 * when the backend rewords it. The shape is what the mover produces — two
 * regular files, so no audio group, so null artist/album/format and
 * track_count 0 — and `origin` is the cache dir they came out of. */
const MOVED_ASIDE_NOTE =
  "Not an album. Copy a file back by hand to use it.";

const movedAsideAlbum: TrashedAlbum = {
  folder: "ABBA - artist image",
  album_artist: null,
  album: null,
  year: null,
  track_count: 0,
  format: null,
  restore_mode: "by_hand",
  restore_note: MOVED_ASIDE_NOTE,
  origin: "/data/cache/artist-images",
  trashed_at: null,
};

const refusedAlbum: TrashedAlbum = {
  folder: "Symlinked Album",
  album_artist: null,
  album: null,
  year: null,
  track_count: 0,
  format: null,
  restore_mode: "refused",
  restore_note: REFUSED_NOTE,
  origin: null,
  trashed_at: null,
};

/** A COPY of what `store_layout._refuse` composes when the Trash directory
 * resolves onto the music library: subject, relation, both settings with their
 * resolved paths, the loss, the fix — in that order, and reaching the client as
 * `str(StoreLayoutError)` inside FastAPI's `detail` on a 503.
 *
 * Hand-kept, like `NO_RECORD_NOTE` above and for the same reason: the string
 * never crosses the OpenAPI schema, so nothing across the boundary can check
 * this copy and it will drift the day the backend rewords the refusal. What the
 * test below pins is not the wording but that the PAGE renders whatever
 * arrived — which is why it asserts the whole string rather than a fragment: a
 * page printing copy of its own would satisfy any fragment this file chose. */
const LAYOUT_REFUSAL =
  "The Trash directory is the music library — emptying it would delete the music" +
  " library. MUSICDROP_TRASH_DIR: '/srv/media/music'; `directory:` in config.yaml:" +
  " '/srv/media/music'. Set MUSICDROP_TRASH_DIR to its own folder.";

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <SettingsTrashPage />
    </QueryClientProvider>,
  );
}

describe("SettingsTrashPage", () => {
  test("lists trashed albums with their meta", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/data/beets/trash" }),
      ),
    );
    renderPage();
    expect(await screen.findByText(/2 Brothers - Dreams/)).toBeInTheDocument();
    expect(screen.getByText("2 tracks · FLAC · 1994")).toBeInTheDocument();
    expect(screen.getByText("/data/beets/trash")).toBeInTheDocument();
  });

  test("a row says when it was trashed, beside a meta line that cannot cut it off", async () => {
    const trashedAt = "2026-09-24T13:18:05.123456Z";
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: [{ ...album, trashed_at: trashedAt }],
          trash_path: "/t",
        }),
      ),
    );
    renderPage();

    const row = (await screen.findByText("2 Brothers - Dreams")).closest("li");
    const time = row?.querySelector("time");
    expect(time).toHaveAttribute("datetime", trashedAt);
    // The zone and locale belong to the reader, so the expected text comes from
    // the formatter. Compared raw: en-US puts U+202F before "PM".
    const when = time?.parentElement;
    expect(when?.textContent).toBe(` · Trashed ${formatTimestamp(trashedAt)}`);
    // jsdom computes no layout, so these pin the classes: one line when the
    // text column has room, two below that with no dot left over, and it is the
    // META that gives ground (`truncate`), never the time (`shrink-0`).
    const meta = screen.getByText("2 tracks · FLAC · 1994");
    expect(meta).toHaveClass("truncate");
    expect(meta.nextElementSibling).toBe(when);
    expect(meta.parentElement).toHaveClass("flex-col", "@sm:flex-row");
    expect(meta.parentElement?.parentElement).toHaveClass("@container");
    expect(when).toHaveClass("shrink-0");
    expect(time?.closest(".truncate")).toBeNull();
    expect(when?.firstElementChild).toHaveClass(
      "hidden",
      "whitespace-pre",
      "@sm:inline",
    );
  });

  test("a row with no meta still says when, and a row with no time says nothing", async () => {
    const trashedAt = "2026-09-24T13:18:05.123456Z";
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: [{ ...movedAsideAlbum, trashed_at: trashedAt }, album],
          trash_path: "/t",
        }),
      ),
    );
    renderPage();

    // No tags were read, so the title is the folder and there is no meta: the
    // time sits directly under the title, with no separator in front of it.
    const title = await screen.findByText("ABBA - artist image");
    expect(title.nextElementSibling?.textContent).toBe(
      `Trashed ${formatTimestamp(trashedAt)}`,
    );

    // The null row: no <time>, no word, no separator, and no empty element
    // holding a gap open — its line is the meta and nothing else.
    const untimed = screen.getByText("2 Brothers - Dreams").closest("li");
    expect(untimed?.querySelector("time")).toBeNull();
    expect(untimed).not.toHaveTextContent(/trashed|unknown/i);
    const meta = screen.getByText("2 tracks · FLAC · 1994");
    expect(meta.nextElementSibling).toBeNull();
    expect(meta.parentElement?.textContent).toBe("2 tracks · FLAC · 1994");
  });

  test("a row with neither meta nor time has no line for them", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [movedAsideAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const title = await screen.findByText("ABBA - artist image");
    expect(title.nextElementSibling).toContainElement(
      screen.getByText("Files moved aside."),
    );
  });

  test("rows render in the order the API sent, never re-sorted", async () => {
    // The order is the backend's. This one is no sort's output: not by time or
    // by name, in either direction, nor with the untimed row first or last.
    const sent: [string, string | null][] = [
      ["M", "2026-09-22T10:00:00Z"],
      ["Z", null],
      ["A", "2026-09-23T10:00:00Z"],
      ["K", "2026-09-21T10:00:00Z"],
    ];
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: sent.map(([name, trashed_at]) => ({
            ...album,
            folder: name,
            album_artist: name,
            album: name,
            trashed_at,
          })),
          trash_path: "/t",
        }),
      ),
    );
    renderPage();

    await screen.findByText("M - M");
    expect(
      screen.getAllByText(/^[A-Z] - [A-Z]$/).map((title) => title.textContent),
    ).toEqual(["M - M", "Z - Z", "A - A", "K - K"]);
  });

  test("shows an empty state when Trash is empty", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [], trash_path: "/t" }),
      ),
    );
    renderPage();
    expect(await screen.findByText(/Trash is empty/i)).toBeInTheDocument();
  });

  test("Empty confirms then DELETEs that folder", async () => {
    let deleted: string | null = null;
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.delete(TRASH_URL, ({ request }) => {
        deleted = new URL(request.url).searchParams.get("folder");
        return HttpResponse.json({ removed: 1 });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(
      await screen.findByRole("button", { name: /Empty Dreams/i }),
    );
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(deleted).toBe("2 Brothers - Dreams"));
  });

  test("Empty all DELETEs /api/trash/all", async () => {
    let called = false;
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.delete(ALL_URL, () => {
        called = true;
        return HttpResponse.json({ removed: 1 });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Empty all" }));
    const dialog = await screen.findByRole("alertdialog");
    // "every album" counted a `by_hand` entry, which holds loose files, as one.
    expect(
      within(dialog).getByText(/Permanently deletes every entry in Trash \(1\)/),
    ).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Empty all" }));

    await waitFor(() => expect(called).toBe(true));
  });

  test("Restore posts the folder and shows the restored result in the calm tone", async () => {
    let posted: unknown = null;
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.post(RESTORE_URL, async ({ request }) => {
        posted = await request.json();
        return HttpResponse.json({
          restored: true,
          reason: "restored",
          album_id: 7,
        });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));
    await waitFor(() =>
      expect(posted).toEqual({ folder: "2 Brothers - Dreams" }),
    );
    const message = await screen.findByText(/Restored to your library/i);
    expect(message).toBeInTheDocument();
    // The other half of "a refusal must not read like a success": the refusal
    // is asserted amber elsewhere, so a tone that is ALWAYS amber would pass
    // that test alone. A success has to be positively calm.
    expect(message).toHaveClass("text-muted-foreground");
    expect(message).not.toHaveClass("text-warning");
  });

  test("a zero-track row keeps Restore enabled and warns that Empty is permanent", async () => {
    // track_count === 0 means "nothing here produced a readable media Item",
    // NOT "no audio" (see the comment in trash_manage.py) — beets' importer
    // reads more than Item.from_path does, so Restore may genuinely work and
    // the button stays.
    const emptyAlbum: TrashedAlbum = {
      folder: "No Audio - Ghost",
      album_artist: null,
      album: null,
      year: null,
      track_count: 0,
      format: null,
      restore_mode: "import",
      restore_note: NO_RECORD_NOTE,
      origin: null,
      trashed_at: null,
    };
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [emptyAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(restore).toBeEnabled();
    expect(
      screen.getByText("No readable audio tags. Empty is permanent."),
    ).toBeInTheDocument();
    expect(restore).toHaveAccessibleDescription(
      /No readable audio tags\. Empty is permanent\.$/,
    );
    // It warns about Empty, so Empty has to say it too, and only it: the
    // outlook line above is Restore's.
    expect(
      screen.getByRole("button", { name: "Empty No Audio - Ghost" }),
    ).toHaveAccessibleDescription("No readable audio tags. Empty is permanent.");
  });

  test("a move-back row names the folder Restore returns it to", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(screen.getByText("Exact restore.")).toBeInTheDocument();
    expect(screen.getByText("/music/2 Brothers/Dreams")).toBeInTheDocument();
    // The promise has to reach the button itself: a sighted user reads the line
    // beside it, a screen-reader user only gets what it is described by.
    expect(restore).toHaveAccessibleDescription(
      /Goes back to\s+\/music\/2 Brothers\/Dreams/,
    );
  });

  test("an import row shows the backend's note verbatim and keeps Restore enabled", async () => {
    // Owner's call: an approximate restore is still a recovery path, so it is
    // warned about, never disabled.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [importedAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(restore).toBeEnabled();
    expect(screen.getByText("Approximate restore.")).toBeInTheDocument();
    expect(screen.getByText(NO_RECORD_NOTE)).toBeInTheDocument();
    // origin survives an import row so the user can put it back by hand.
    expect(screen.getByText("/old-library/Old Band/Demos")).toBeInTheDocument();
    // A FRAGMENT is enough here: what it needs to prove is that the note
    // reaches the button's accessible description at all.
    expect(restore).toHaveAccessibleDescription(/origin unknown/i);
    expect(restore).toHaveAccessibleDescription(
      /Was at\s+\/old-library\/Old Band\/Demos/,
    );
    expect(screen.queryByText("Exact restore.")).not.toBeInTheDocument();
    // It has tracks, so there is no no-tags line for Empty to point at.
    expect(
      screen.getByRole("button", { name: "Empty Demos" }),
    ).not.toHaveAttribute("aria-describedby");
  });

  test("a zero-track move-back row only says why it has no track details", async () => {
    // The row this feature exists for: an audio-free husk WITH a recorded
    // origin is moved back whole, so its line explains the missing meta and
    // adds no warning beside the exact promise.
    const husk: TrashedAlbum = {
      folder: "Scans (LP)",
      album_artist: null,
      album: null,
      year: null,
      track_count: 0,
      format: null,
      restore_mode: "move_back",
      restore_note: null,
      origin: "/music/Some Artist/Some Album/Scans (LP)",
      trashed_at: null,
    };
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [husk], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(restore).toBeEnabled();
    // The whole string, so the other arm's "Empty is permanent." fails it.
    expect(screen.getByText("No readable audio tags.")).toBeInTheDocument();
    expect(restore).toHaveAccessibleDescription(
      /Goes back to .*No readable audio tags\.$/,
    );
    // Nothing on this row is about Empty, so Empty is described by nothing.
    expect(
      screen.getByRole("button", { name: "Empty Scans (LP)" }),
    ).not.toHaveAttribute("aria-describedby");
  });

  test("a row that has tracks is not told its tags were unreadable", async () => {
    // The other direction of the same guard, and the direction nothing pinned:
    // dropping `album.track_count === 0` from it left the whole frontend suite
    // green while this row rendered "2 tracks · FLAC · 1994" above "No readable
    // audio tags." The hint explains an EMPTY meta line; on a row that has one
    // it contradicts what it sits under.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(screen.getByText("2 tracks · FLAC · 1994")).toBeInTheDocument();
    expect(
      screen.queryByText(/no readable audio tags/i),
    ).not.toBeInTheDocument();
    expect(restore).not.toHaveAccessibleDescription(/no readable audio tags/i);
    // Positive control for the matcher: this row IS described — by its outlook
    // line — so the assertion above cannot be passing on an empty description.
    expect(restore).toHaveAccessibleDescription(/Goes back to/);
  });

  test("Restore explains an occupied origin instead of failing generically", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.post(RESTORE_URL, () =>
        HttpResponse.json({
          restored: false,
          reason: "origin_occupied",
          album_id: null,
        }),
      ),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));
    // The whole string: README quotes it, and the backend answers this one
    // reason for every occupant, including a DANGLING symlink — so it must not
    // say "folder", nor that something is "in" it.
    const message = await screen.findByText(
      "Something is at the original path. Clear it, then retry.",
    );
    expect(screen.queryByText(/^Couldn’t restore$/)).not.toBeInTheDocument();
    // A refusal must not be painted like the success it replaces.
    expect(message).toHaveClass("text-warning");
  });

  test("a row lets its actions wrap below the text rather than squeezing it", async () => {
    // Both halves or neither: `flex-wrap` with a 0 basis never wraps, and a
    // 16rem basis without `flex-wrap` squeezes the actions off a narrow row
    // instead. jsdom computes no layout, so this pins the pair that makes the
    // 390px reflow possible — the reflow itself is a browser check.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    renderPage();

    const row = (await screen.findByText(/2 Brothers - Dreams/)).closest("li");
    expect(row).toHaveClass("flex-wrap");
    expect(row?.firstElementChild).toHaveClass("basis-64", "grow");
  });

  test("an approximate row can shrink below its longest unbreakable path segment", async () => {
    // The warning arm nests the note in a flex item, which defaults to
    // `min-width: auto` — a floor set by the longest token inside it.
    // `overflow-wrap` (the `break-words` on the path) picks where LINES break
    // and does NOT lower that floor, so without `min-w-0` an origin with no
    // separator to break at pushes the whole page sideways. Measured at 320px
    // with an 85-character space-free path: scrollWidth 633 vs clientWidth 305,
    // and 305 once this class is present. jsdom computes no layout, so this
    // pins the class; the overflow itself is a browser check.
    const unbreakable = {
      ...album,
      restore_mode: "import" as const,
      restore_note: "No record of where this came from.",
      origin:
        "/music/Godspeed_You_Black_Emperor_Lift_Your_Skinny_Fists_Like_Antennas/Disc_One",
    };
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [unbreakable], trash_path: "/t" }),
      ),
    );
    renderPage();

    const path = await screen.findByText(unbreakable.origin);
    expect(path).toHaveClass("break-words");
    // The flex item between the warning icon and the path must have a floor of
    // zero, or the path's min-content width becomes the row's.
    expect(path.closest("p")?.querySelector(":scope > span")).toHaveClass(
      "min-w-0",
    );
  });

  test("a restore that never landed says why instead of going quiet", async () => {
    // The backend refuses a restore with a 503 when the music share is not
    // mounted, and words the reason itself. Nothing read `restore.isError`, so
    // the button just stopped spinning and the row was byte-identical to
    // before the click — the sentence existed and could not reach anyone.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.post(RESTORE_URL, () =>
        HttpResponse.json(
          { detail: "The music library isn’t readable. Is the share mounted?" },
          { status: 503 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Is the share mounted\?/i);
    // Destructive, not the amber a refusal gets: the request failed outright.
    expect(alert).toHaveClass("text-destructive");
    // And the row is still usable — a failure must not strand the control.
    expect(screen.getByRole("button", { name: /^Restore$/ })).toBeEnabled();
  });

  test("retrying after a refusal drops the stale outcome", async () => {
    // Two answers to one click is worse than one: the amber "already there"
    // from the first attempt reads as current beside the new red failure.
    let call = 0;
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.post(RESTORE_URL, () => {
        call += 1;
        return call === 1
          ? HttpResponse.json({
              restored: false,
              reason: "origin_occupied",
              album_id: null,
            })
          : HttpResponse.json({ detail: "Server fell over" }, { status: 500 });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));
    expect(
      await screen.findByText(/something is at the original path/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^Restore$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Server fell over/,
    );
    expect(
      screen.queryByText(/something is at the original path/i),
    ).not.toBeInTheDocument();
  });

  test("the approximate row is marked by an icon AND colour, the exact row by neither", async () => {
    // A note that communicates by colour alone is not acceptable, and one that
    // communicates by words alone is not glanceable. Both arms are asserted
    // because dropping the icon leaves the words behind and looks fine.
    const outlookOf = (button: HTMLElement) =>
      document.getElementById(
        (button.getAttribute("aria-describedby") ?? "").split(" ")[0],
      );

    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [importedAlbum], trash_path: "/t" }),
      ),
    );
    const { unmount } = renderPage();
    const importOutlook = outlookOf(
      await screen.findByRole("button", { name: /^Restore$/ }),
    );
    const icon = importOutlook?.querySelector("svg");
    expect(icon).toBeInTheDocument();
    expect(icon).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText("Approximate restore.")).toHaveClass(
      "text-warning",
    );
    unmount();

    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    renderPage();
    const exactOutlook = outlookOf(
      await screen.findByRole("button", { name: /^Restore$/ }),
    );
    expect(exactOutlook?.querySelector("svg")).toBeNull();
    expect(screen.getByText("Exact restore.")).toHaveClass("text-foreground");
  });

  test("both arms' origin paths can break, so a long one cannot pan the row", async () => {
    // jsdom computes no layout, so this pins the classes the 320px browser
    // measurement depends on — one per arm, since they are separate elements
    // and a mutant can drop either alone.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: [album, importedAlbum],
          trash_path: "/t",
        }),
      ),
    );
    renderPage();

    expect(await screen.findByText("/music/2 Brothers/Dreams")).toHaveClass(
      "break-words",
    );
    expect(screen.getByText("/old-library/Old Band/Demos")).toHaveClass(
      "break-words",
    );
  });

  test("the header points at the per-row promise instead of making one", async () => {
    // The second assertion is a BLACKLIST of one phrasing: a paraphrase that
    // makes the same false promise ("Restore puts one back exactly as it was")
    // renders and passes here untouched. What it pins is the pair — that the
    // header defers to the row, and that the one wording which actually
    // shipped, and was wrong for every `import` row, cannot come back.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    renderPage();

    expect(
      await screen.findByText(/Each row says what Restore will do/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/puts one back as-is/i)).not.toBeInTheDocument();
    // A `by_hand` row has no Restore and holds no album, so neither the old
    // per-row promise nor "every album" can come back.
    expect(
      screen.queryByText(/where Restore will put it/i),
    ).not.toBeInTheDocument();
  });

  test("Restore surfaces the already-in-library result", async () => {
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
      http.post(RESTORE_URL, () =>
        HttpResponse.json({
          restored: false,
          reason: "already_in_library",
          album_id: null,
        }),
      ),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^Restore$/ }));
    expect(
      await screen.findByText(/Already in your library/i),
    ).toBeInTheDocument();
  });
  test("a refused row offers neither of its own controls and says why", async () => {
    // Both per-row routes refuse the symlink LEXICALLY — on the child being a
    // link, before resolving it and without ever following it — and answer 404
    // before doing any work, so a live Restore and a live Empty here can only
    // produce an error. Disabled — not hidden: the row still has to read as one
    // that HAS these controls, or "cannot be restored" looks like a missing UI.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [refusedAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    const empty = screen.getByRole("button", { name: /Empty Symlinked Album/i });
    expect(restore).toBeDisabled();
    expect(empty).toBeDisabled();
    // The reason is visible, in the same place the import note is shown...
    expect(screen.getByText(REFUSED_NOTE)).toBeInTheDocument();
    // ...and reaches BOTH controls, not only the one it renders beside.
    expect(restore).toHaveAccessibleDescription(/never moved/i);
    expect(empty).toHaveAccessibleDescription(/Empty all removes the link, not its files/i);
    // The heading must not keep promising a restore that cannot happen.
    expect(screen.getByText("Can’t be restored.")).toBeInTheDocument();
    expect(screen.queryByText("Approximate restore.")).not.toBeInTheDocument();
    // Empty all is the ONE route that clears this entry: never disabled here.
    expect(screen.getByRole("button", { name: "Empty all" })).toBeEnabled();
  });

  test("a refused row disables its own controls and nothing else's", async () => {
    // The other half of the claim above. Asserted in ONE listing, per row, so a
    // mutant that disables every row (or none) fails here rather than passing
    // three single-row tests that each only ever look at their own arm. The
    // moved-aside row rides along for the same reason: it is the one arm whose
    // Restore is absent rather than disabled.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: [album, importedAlbum, refusedAlbum, movedAsideAlbum],
          trash_path: "/t",
        }),
      ),
    );
    renderPage();
    await screen.findByText(/2 Brothers - Dreams/);

    const rowOf = (title: RegExp) => {
      const row = screen.getByText(title).closest("li");
      if (!row) throw new Error(`no row for ${title.source}`);
      return row;
    };
    const controls = (title: RegExp) => ({
      restore: within(rowOf(title)).getByRole("button", { name: /^Restore$/ }),
      empty: within(rowOf(title)).getByRole("button", { name: /^Empty / }),
    });

    const exact = controls(/2 Brothers - Dreams/);
    const imported = controls(/Old Band - Demos/);
    // Titled by its folder alone now — nothing was read from its tags, so
    // there is no artist to name.
    const refused = controls(/^Symlinked Album$/);

    expect(exact.restore).toBeEnabled();
    expect(exact.empty).toBeEnabled();
    expect(imported.restore).toBeEnabled();
    expect(imported.empty).toBeEnabled();
    expect(refused.restore).toBeDisabled();
    expect(refused.empty).toBeDisabled();

    const movedAside = rowOf(/^ABBA - artist image$/);
    expect(
      within(movedAside).queryByRole("button", { name: /^Restore$/ }),
    ).toBeNull();
    expect(
      within(movedAside).getByRole("button", { name: /^Empty / }),
    ).toBeEnabled();
  });

  test("a refused row drops the zero-track line, which would be false on it", async () => {
    // The line goes on `refused` alone, not on the track count: "Empty is
    // permanent." would sit beside a disabled Empty, and "No readable audio
    // tags." names the wrong cause — nothing under the link was unreadable,
    // nothing under it was read — so the backend's note is left
    // to explain the row. The fixture is zero-track because the rows MusicDrop
    // itself creates are (see `REFUSED_NOTE`), which makes this the rendered
    // default rather than a corner; a refused row that did arrive with tracks
    // takes the same arm, by `album.track_count === 0` rather than by `!refused`.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [refusedAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const restore = await screen.findByRole("button", { name: /^Restore$/ });
    expect(
      screen.queryByText(/no readable audio tags/i),
    ).not.toBeInTheDocument();
    expect(restore).not.toHaveAccessibleDescription(/no readable audio tags/i);
    // Positive control for the matcher itself: without it the assertion above
    // also passes on a button that is described by nothing at all.
    expect(restore).toHaveAccessibleDescription(/never moved/i);
  });

  test("a moved-aside row keeps Empty, renders no Restore, and says why", async () => {
    // `restore_album` short-circuits a `moved="files"` entry to
    // `could_not_restore` without running an import — there is no restore to
    // offer at any point — while both Empty routes reach it normally. So this
    // is the one arm where the button is absent rather than disabled, and the
    // backend's note is what tells the user how to put a file back.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [movedAsideAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    const empty = await screen.findByRole("button", {
      name: /Empty ABBA - artist image/i,
    });
    expect(empty).toBeEnabled();
    expect(screen.queryByRole("button", { name: /^Restore$/ })).toBeNull();
    expect(screen.getByText("Files moved aside.")).toBeInTheDocument();
    expect(screen.getByText(MOVED_ASIDE_NOTE)).toBeInTheDocument();
    expect(screen.getByText("/data/cache/artist-images")).toBeInTheDocument();
    // The labels of the arms that DO have a restore must not appear here: one
    // promises an approximate one, the other describes a disabled button.
    expect(screen.queryByText("Approximate restore.")).not.toBeInTheDocument();
    expect(screen.queryByText("Can’t be restored.")).not.toBeInTheDocument();
    // Loose files are not an album, so missing audio tags explain nothing here.
    expect(
      screen.queryByText(/no readable audio tags/i),
    ).not.toBeInTheDocument();
    // The note is the only control-level explanation left, so it has to reach
    // the one control that remains.
    expect(empty).toHaveAccessibleDescription(/copy a file back by hand/i);
    expect(screen.getByRole("button", { name: "Empty all" })).toBeEnabled();
  });

  test("a row with an artist but no album prints its folder once", async () => {
    // The folder enters the title whenever `album` is null — a loose file
    // tagged with an artist and no album does that — while the subtitle
    // fallback was gated on BOTH tags being null, so this row printed
    // "X Folder" in the title and again underneath it.
    const artistOnly: TrashedAlbum = {
      folder: "X Folder",
      album_artist: "Xartist",
      album: null,
      year: null,
      track_count: 0,
      format: null,
      restore_mode: "import",
      restore_note: NO_RECORD_NOTE,
      origin: null,
      trashed_at: null,
    };
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [artistOnly], trash_path: "/t" }),
      ),
    );
    renderPage();

    expect(
      await screen.findByText("Xartist - X Folder"),
    ).toBeInTheDocument();
    expect(screen.queryByText("X Folder")).toBeNull();
  });

  test("a row with no artist and no album is titled by its folder alone", async () => {
    // "Unknown artist - ABBA - artist image" invented an artist for an entry
    // that never had one. Both null means nothing was read from tags, so the
    // folder IS the name — and it must appear ONCE: the subtitle used to fall
    // back to the same folder, printing it twice on the very rows this fixes.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [movedAsideAlbum], trash_path: "/t" }),
      ),
    );
    renderPage();

    expect(
      await screen.findByText("Files moved aside."),
    ).toBeInTheDocument();
    expect(screen.getAllByText("ABBA - artist image")).toHaveLength(1);
    expect(screen.queryByText(/Unknown artist/)).not.toBeInTheDocument();
  });

  test("the moved-aside confirm names the entry and does not call it an album", async () => {
    let deleted: string | null = null;
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [movedAsideAlbum], trash_path: "/t" }),
      ),
      http.delete(TRASH_URL, ({ request }) => {
        deleted = new URL(request.url).searchParams.get("folder");
        return HttpResponse.json({ removed: 1 });
      }),
    );
    const user = userEvent.setup();
    renderPage();

    await user.click(
      await screen.findByRole("button", { name: /Empty ABBA - artist image/i }),
    );
    const dialog = await screen.findByRole("alertdialog");
    expect(
      within(dialog).getByText(
        "Permanently deletes “ABBA - artist image” from Trash. This can’t be undone.",
      ),
    ).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(deleted).toBe("ABBA - artist image"));
  });

  test("the confirm tells two copies of one album apart by their time", async () => {
    const newer = "2026-09-24T13:18:05Z";
    const older = "2026-08-02T09:05:00Z";
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({
          albums: [
            { ...album, folder: "2 Brothers - Dreams (2)", trashed_at: newer },
            { ...album, trashed_at: older },
          ],
          trash_path: "/t",
        }),
      ),
    );
    const user = userEvent.setup();
    renderPage();

    const buttons = await screen.findAllByRole("button", { name: "Empty Dreams" });
    expect(buttons).toHaveLength(2);
    // `textContent`, because getByText would fold the U+202F en-US puts before
    // "PM" on the page but not in the expected string.
    const body = async () =>
      (await screen.findByRole("alertdialog")).querySelector(
        '[data-slot="alert-dialog-description"]',
      )?.textContent;

    await user.click(buttons[1]);
    expect(await body()).toBe(
      `Permanently deletes “2 Brothers - Dreams” (trashed ${formatTimestamp(older)}) from Trash. This can’t be undone.`,
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());

    await user.click(buttons[0]);
    expect(await body()).toBe(
      `Permanently deletes “2 Brothers - Dreams” (trashed ${formatTimestamp(newer)}) from Trash. This can’t be undone.`,
    );
  });

  test("the confirm breaks a name that has no space to break at", async () => {
    // jsdom has no layout, so the class is what a test can hold on to.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ albums: [album], trash_path: "/t" }),
      ),
    );
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Empty Dreams" }));
    expect(
      within(await screen.findByRole("alertdialog")).getByText(
        "Permanently deletes “2 Brothers - Dreams” from Trash. This can’t be undone.",
      ),
    ).toHaveClass("wrap-anywhere");
  });

  test("a listing 503 shows the server's own sentence under the headline", async () => {
    // GET /api/trash answers 503 when the Trash directory or the origin store
    // now sits where using it would destroy data (`app/api/trash.py::_store`).
    // That sentence names the setting to change and both resolved paths — the
    // only thing on this screen the operator can act on — and the page dropped
    // it on the floor, saying "Couldn't load Trash." and nothing else.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.json({ detail: LAYOUT_REFUSAL }, { status: 503 }),
      ),
    );
    renderPage();

    // Inside the alert, not merely somewhere on the page: the live region is
    // announced as a whole, so a sentence outside it is one a screen reader
    // never hears.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t load Trash.");
    const sentence = within(alert).getByText(LAYOUT_REFUSAL);
    // Secondary to the headline, which keeps the destructive tone to itself.
    expect(sentence).toHaveClass("text-muted-foreground");
    expect(within(alert).getByText("Couldn’t load Trash.")).toHaveClass(
      "text-destructive",
    );
    // Two absolute paths in one sentence, so it has to wrap rather than push
    // the page sideways. `break-words` chooses where lines break; `w-full` is
    // what stops this flex item from sizing to its own min-content — see the
    // page, and `RestoreOutlook` for why one class does not do both jobs.
    expect(sentence).toHaveClass("break-words");
    expect(alert).toHaveClass("w-full");
    // The retry is untouched by any of this.
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  test("a listing failure with no usable detail adds nothing to the headline", async () => {
    // A proxy's HTML 502, a dropped connection, a bodyless 5xx: nobody wrote a
    // sentence for a user here. `error.message` is never empty in this branch —
    // it is "Failed to fetch", or our own "Something went wrong" — so rendering
    // the message rather than the detail would put transport noise under the
    // headline dressed as the server's advice, and send the operator hunting
    // for a setting no one named.
    server.use(
      http.get(TRASH_URL, () =>
        HttpResponse.text("<html>502 Bad Gateway</html>", { status: 502 }),
      ),
    );
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t load Trash.");
    // The WHOLE alert, not a `queryByText` per phrase: naming the strings this
    // test happens to think of would pass on any second line it did not.
    expect(alert.textContent).toBe("Couldn’t load Trash.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });
});
