import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { PlaylistDetailPage } from "@/pages/playlists/PlaylistDetailPage";
import { containerQueryVariants, unwiredContainerQueries } from "@/test/containerQuery";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/msw-server";

// Cross-page/async outcomes toast (spec §2). Mocked module-wide: the page
// imports `toast` from sonner; no Toaster is mounted in unit tests.
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { toast } from "sonner";

const toastSuccess = vi.mocked(toast.success);

// Per-test override for the remove mutation. Null (the default) passes through
// to the real msw-backed hook, so every other test is unaffected. The
// rapid-remove race test swaps in a fake whose mutate() records each call's
// onSuccess — letting both run against the same render, the concurrency a
// single shared TanStack observer would otherwise collapse to the last call
// (hiding the resurrection this fix targets).
const removeOverride = vi.hoisted(() => ({
  current: null as null | (() => unknown),
}));

// Per-test override for the reorder mutation. Null (the default) passes through
// to the real msw-backed hook. The same-snapshot test swaps in a fake whose
// mutate() records each PUT body WITHOUT settling — no refetch reseeds the
// optimistic tracklist, so the rendered order stays exactly what the optimistic
// update produced when we compare it against the last recorded body.
const reorderOverride = vi.hoisted(() => ({
  current: null as null | (() => unknown),
}));

vi.mock("@/api/usePlaylists", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/usePlaylists")>();
  return {
    ...actual,
    useRemoveEntry: ((id: string) =>
      removeOverride.current
        ? removeOverride.current()
        : actual.useRemoveEntry(id)) as typeof actual.useRemoveEntry,
    useReorderTracks: ((id: string) =>
      reorderOverride.current
        ? reorderOverride.current()
        : actual.useReorderTracks(id)) as typeof actual.useReorderTracks,
  };
});

// A render probe for the memoized rows: PlaylistTrackRow calls formatDuration
// exactly once per render (its only call site in the page), so counting the
// spy's invocations tells us precisely which rows re-rendered. Passthrough (the
// real formatter still runs) so no other test's duration text changes.
vi.mock("@/lib/format", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/format")>();
  return { ...actual, formatDuration: vi.fn(actual.formatDuration) };
});

import { formatDuration } from "@/lib/format";

const formatDurationSpy = vi.mocked(formatDuration);

const ID = "a".repeat(32);
const BASE = `${window.location.origin}/api/playlists/${ID}`;
const USERS = `${window.location.origin}/api/plex/users`;
const SEARCH = `${window.location.origin}/api/search`;

function detail(tracks: Array<Record<string, unknown>>, name = "Late night") {
  const pending = tracks.filter((t) => t.pending).length;
  return {
    id: ID,
    name,
    description: "",
    track_count: tracks.length - pending,
    pending_count: pending,
    target_plex_users: [],
    sync_to_owner: true,
    plex: {},
    created_at: "2026-06-06T00:00:00+00:00",
    updated_at: "2026-06-06T00:00:00+00:00",
    artwork_hash: null,
    cover_album_ids: [],
    tracks,
  };
}

/** A resolved row: carries a library `id` and a stable `uid` (here `u<id>`). */
function track(id: number, title: string, available = true) {
  return {
    uid: `u${id}`,
    id,
    title,
    artist: "Artist",
    album: "Album",
    duration_seconds: 200,
    available,
    pending: false,
  };
}

/** A pending (unmatched) entry: no library id, remembered metadata only. */
function pendingTrack(
  uid: string,
  title: string,
  extra: Record<string, unknown> = {},
) {
  return {
    uid,
    id: null,
    title,
    artist: "Ghost",
    album: "",
    duration_seconds: null,
    available: false,
    pending: true,
    ...extra,
  };
}

/** A tiny image File for the artwork picker (PNG magic bytes; content is
 * irrelevant — the server sniffs the type, the client just ships the bytes). */
function makeImageFile(name = "art.png", type = "image/png"): File {
  return new File([new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10])], name, {
    type,
  });
}

/** The playlist artwork cap, spelled out rather than imported from the page.
 *
 * Deliberately NOT shared with the component's `MAX_ARTWORK_BYTES`: importing it
 * would make both sides move together and the boundary tests below could no
 * longer fail if the constant drifted off the server's `_MAX_ARTWORK_BYTES`
 * (backend/app/api/playlists.py). This literal is the oracle. */
const ARTWORK_CAP_BYTES = 8 * 1024 * 1024;

/** A PNG-typed File of exactly `bytes` bytes — really that many, no `size`
 * stubbing, so `File.size` means what the browser would mean by it. */
function makeImageFileOfSize(bytes: number, name = "big.png"): File {
  const buf = new Uint8Array(bytes);
  buf.set([137, 80, 78, 71, 13, 10, 26, 10]);
  return new File([buf], name, { type: "image/png" });
}

/** The words of a live-region text, with the page's repeat-announcement token
 * stripped. Every announcement appends a run of invisible zero-width spaces
 * (a DOM change that forces even a byte-identical repeat to be announced —
 * see the page's `announce`), so text assertions pin the words with that
 * token removed. */
function words(text: string): string {
  return text.replace(/\u200B/g, "");
}

/** A `TypedSearchPage` (`type=tracks`) carrying the given track hits. */
function trackSearchPage(
  hits: Array<{
    id: number;
    title: string;
    artist: string;
    album: string;
    album_id: number | null;
    duration_seconds: number | null;
  }>,
) {
  return {
    type: "tracks",
    artists: [],
    albums: [],
    tracks: hits,
    total: hits.length,
    limit: 20,
    offset: 0,
  };
}

/** One account as `/api/plex/users` lists it, with every field the wire
 * carries: a shared account with no Music share filter unless `extra` says
 * otherwise. */
function plexUser(
  id: string,
  name: string,
  extra: Partial<{
    home: boolean;
    owner: boolean;
    labels: string[];
    excluded_labels: string[];
  }> = {},
) {
  return {
    id,
    name,
    home: true,
    owner: false,
    labels: [] as string[],
    excluded_labels: [] as string[],
    ...extra,
  };
}

/** The account-list row (`<li>`) around one of its controls. */
function listItemOf(el: HTMLElement): HTMLElement {
  const item = el.closest("li");
  if (!item) throw new Error("control outside a list item");
  return item;
}

const PARTNER = plexUser("7", "Partner");
const KID = plexUser("8", "Kid");
/** The owner, as the server lists it: first, id "admin", their Plex username. */
const OWNER = plexUser("admin", "Elienop", { owner: true });

describe("PlaylistDetailPage", () => {
  // The detail page now discovers Plex users for the target picker. Default to
  // "no users" so existing tests don't hit an unhandled request; tests that care
  // register their own /api/plex/users handler (which takes precedence).
  beforeEach(() => {
    toastSuccess.mockClear();
    formatDurationSpy.mockClear();
    server.use(http.get(USERS, () => HttpResponse.json({ users: [] })));
  });

  test("renders the tracklist", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    expect(await screen.findByText("Late night")).toBeInTheDocument();
    expect(screen.getByText("Alpha")).toBeInTheDocument();
    expect(screen.getByText("Beta")).toBeInTheDocument();
  });

  test("the header shows the playlist cover collage", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          cover_album_ids: [11, 22, 33, 44],
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Late night");
    const collage = document.querySelector(
      '[data-slot="playlist-cover-collage"]',
    );
    expect(collage).not.toBeNull();
    expect(collage?.querySelectorAll("img")).toHaveLength(4);
  });

  test("removes a track", async () => {
    let removed = false;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail(
            removed
              ? [track(2, "Beta")]
              : [track(1, "Alpha"), track(2, "Beta")],
          ),
        ),
      ),
      http.delete(`${BASE}/entries/u1`, () => {
        removed = true;
        return HttpResponse.json(detail([track(2, "Beta")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /remove alpha/i }),
    );
    await waitFor(() =>
      expect(screen.queryByText("Alpha")).not.toBeInTheDocument(),
    );
  });

  test("reorder posts entry uids", async () => {
    let body: string[] | null = null;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.put(`${BASE}/tracks`, async ({ request }) => {
        body = ((await request.json()) as { entry_uids: string[] }).entry_uids;
        return HttpResponse.json(detail([track(2, "Beta"), track(1, "Alpha")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /move alpha down/i }),
    );
    // The new order is Beta (u2) then Alpha (u1) — sent as the full uid list.
    await waitFor(() => expect(body).toEqual(["u2", "u1"]));
  });

  // ——— Row memoization (perf: no whole-list reconcile on header state churn) ———

  test("typing in the rename input does not re-render any track row", async () => {
    // A few rows is enough to prove the mechanism (the real playlists hold
    // thousands, which is what made the per-keystroke reconcile expensive).
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail([track(1, "Alpha"), track(2, "Beta"), track(3, "Gamma")]),
        ),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    // Enter rename mode — a header-only state change (no tracklist mutation).
    await userEvent.click(screen.getByRole("button", { name: /edit name/i }));
    const input = screen.getByRole("textbox", { name: /playlist name/i });
    // Forget every render up to here; from now on we only churn header state.
    formatDurationSpy.mockClear();
    // Each keystroke bumps draftName → the page re-renders. With memoized rows
    // whose callbacks are stable, NONE of the three rows' props change, so not
    // one row re-renders (5 keystrokes × 3 rows = 15 avoided reconciles). The
    // pre-fix build recreated per-row closures every render, re-rendering all.
    await userEvent.type(input, "abcde");
    expect(formatDurationSpy).not.toHaveBeenCalled();
  });

  test("a reorder re-renders only the rows whose position changed, not untouched rows", async () => {
    // Distinct durations so the render probe can attribute each re-render to a
    // specific row by its formatDuration argument.
    const rows = [
      { ...track(1, "Alpha"), duration_seconds: 101 },
      { ...track(2, "Beta"), duration_seconds: 102 },
      { ...track(3, "Gamma"), duration_seconds: 103 },
    ];
    server.use(http.get(BASE, () => HttpResponse.json(detail(rows))));
    // Record the PUT without settling, so no refetch reseed muddies the count —
    // we observe exactly the optimistic re-render.
    reorderOverride.current = () => ({ mutate: () => {}, isError: false });
    try {
      renderWithProviders(<PlaylistDetailPage />, {
        route: `/playlists/${ID}`,
        path: "/playlists/:playlistId",
      });
      await screen.findByText("Alpha");
      formatDurationSpy.mockClear();
      // Swap Alpha (pos 1) and Beta (pos 2). Gamma (pos 3) is untouched.
      fireEvent.click(screen.getByRole("button", { name: /move alpha down/i }));
      await waitFor(() => {
        const order = screen
          .getAllByRole("row")
          .slice(1)
          .map((r) => r.textContent);
        expect(order[0]).toContain("Beta");
      });
      const durations = formatDurationSpy.mock.calls.map((c) => c[0]);
      // The two swapped rows re-render (their position/isFirst/isLast changed)…
      expect(durations).toContain(101); // Alpha
      expect(durations).toContain(102); // Beta
      // …while the untouched row stays memoized (never re-formatted).
      expect(durations).not.toContain(103); // Gamma
    } finally {
      reorderOverride.current = null;
    }
  });

  test("the reorder PUT body derives from the same snapshot as the optimistic order", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail([track(1, "Alpha"), track(2, "Beta"), track(3, "Gamma")]),
        ),
      ),
    );
    const bodies: string[][] = [];
    reorderOverride.current = () => ({
      mutate: (uids: string[]) => bodies.push(uids),
      isError: false,
    });
    try {
      renderWithProviders(<PlaylistDetailPage />, {
        route: `/playlists/${ID}`,
        path: "/playlists/:playlistId",
      });
      await screen.findByText("Alpha");
      // Two "move Alpha down" clicks in ONE commit (native .click, no act flush
      // between them, so both hit the same render's handler). The buggy build
      // applied both swaps to the optimistic state (functional updater) but
      // computed each PUT body from the stale render snapshot — the last body
      // then lagged the visible order by a move.
      const down = screen.getByRole("button", { name: /move alpha down/i });
      act(() => {
        down.click();
        down.click();
      });
      // Read the optimistic order off the DOM and map it back to uids.
      const uidByTitle: Record<string, string> = {
        Alpha: "u1",
        Beta: "u2",
        Gamma: "u3",
      };
      const rows = screen.getAllByRole("row").slice(1); // drop the header row
      const domOrder = rows.map(
        (row) =>
          uidByTitle[
            (["Alpha", "Beta", "Gamma"].find((t) =>
              within(row).queryByText(t),
            ) ?? "") as string
          ],
      );
      // The order the server would persist must equal the order on screen.
      expect(bodies.at(-1)).toEqual(domOrder);
    } finally {
      reorderOverride.current = null;
    }
  });

  test("announces a reorder via the status region", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.put(`${BASE}/tracks`, () =>
        HttpResponse.json(detail([track(2, "Beta"), track(1, "Alpha")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /move alpha down/i }),
    );
    expect(
      await screen.findByText(/moved alpha to position 2/i),
    ).toBeInTheDocument();
  });

  test("announces a removal via the status region", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.delete(`${BASE}/entries/u1`, () =>
        HttpResponse.json(detail([track(2, "Beta")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /remove alpha/i }),
    );
    expect(await screen.findByText(/removed alpha/i)).toBeInTheDocument();
  });

  test("surfaces a reorder failure", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.put(`${BASE}/tracks`, () => new HttpResponse(null, { status: 500 })),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /move alpha down/i }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /couldn.t save the new order/i,
    );
  });

  test("surfaces a remove failure", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.delete(
        `${BASE}/entries/u1`,
        () => new HttpResponse(null, { status: 500 }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /remove alpha/i }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /couldn.t remove the track/i,
    );
  });

  test("two rapid removes drop both rows without resurrecting the first-removed", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
    );
    // Capture each remove's onSuccess so BOTH run against the same render — the
    // window where a closure-captured array re-adds the first-removed row.
    const pending: Array<() => void> = [];
    removeOverride.current = () => ({
      mutate: (_uid: string, opts?: { onSuccess?: () => void }) => {
        if (opts?.onSuccess) pending.push(opts.onSuccess);
      },
      isError: false,
    });
    try {
      renderWithProviders(<PlaylistDetailPage />, {
        route: `/playlists/${ID}`,
        path: "/playlists/:playlistId",
      });
      await screen.findByText("Alpha");
      // Fire both removes off the SAME render (onSuccess deferred to `pending`).
      fireEvent.click(screen.getByRole("button", { name: /remove alpha/i }));
      fireEvent.click(screen.getByRole("button", { name: /remove beta/i }));
      expect(pending).toHaveLength(2);
      // Run both onSuccess: each must drop only its OWN uid from the latest
      // list, so both rows are gone — the buggy closure array resurrects one.
      act(() => pending.forEach((cb) => cb()));
      expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
      expect(screen.queryByText("Beta")).not.toBeInTheDocument();
    } finally {
      removeOverride.current = null;
    }
  });

  test("two rapid removes emptying the list focus the empty state, not a vanished survivor", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
    );
    // Defer both removes' onSuccess so they run against the SAME render — the
    // window where each afterRemoval snapshot (render list minus only its own
    // uid) still shows one survivor, so neither would see length 0.
    const pending: Array<() => void> = [];
    removeOverride.current = () => ({
      mutate: (_uid: string, opts?: { onSuccess?: () => void }) => {
        if (opts?.onSuccess) pending.push(opts.onSuccess);
      },
      isError: false,
    });
    try {
      renderWithProviders(<PlaylistDetailPage />, {
        route: `/playlists/${ID}`,
        path: "/playlists/:playlistId",
      });
      await screen.findByText("Alpha");
      fireEvent.click(screen.getByRole("button", { name: /remove alpha/i }));
      fireEvent.click(screen.getByRole("button", { name: /remove beta/i }));
      expect(pending).toHaveLength(2);
      // Run both onSuccess: the post-removal state empties, so the LAST focus
      // request must land on the empty state. Deciding survivor/empty off the
      // stale render list leaves focus stranded (the requested survivor row is
      // now unmounted), so the empty copy never takes focus.
      act(() => pending.forEach((cb) => cb()));
      await waitFor(() => {
        const active = document.activeElement as HTMLElement | null;
        expect(active?.textContent ?? "").toContain("No tracks yet");
      });
    } finally {
      removeOverride.current = null;
    }
  });

  test("shows unavailable tracks as such", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(9, "Gone", false)])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument();
  });

  // ——— Pending (unmatched import) rows ———

  test("renders a pending row with its badge and source metadata", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail([
            pendingTrack("u1", "Lost", { artist: "X", source: "Ghost - Lost" }),
          ]),
        ),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The remembered metadata renders…
    expect(await screen.findByText("Lost")).toBeInTheDocument();
    expect(screen.getByText("X")).toBeInTheDocument();
    // …with the original source text carried as a title tooltip (for a bare-path
    // m3u entry it's the only "it was this" identity).
    expect(screen.getByTitle("Ghost - Lost")).toBeInTheDocument();
    // …flagged with a "Pending" badge…
    expect(screen.getByText(/pending/i)).toBeInTheDocument();
    // …offering a Match action instead of a playable/linked title (there is no
    // library track behind it, so nothing links out).
    expect(
      screen.getByRole("button", { name: /match lost/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /lost/i }),
    ).not.toBeInTheDocument();
    // The header counts it as unmatched.
    expect(screen.getByText(/1 unmatched/i)).toBeInTheDocument();
  });

  test("resolves a pending row via the match picker", async () => {
    let patchBody: unknown = null;
    let resolved = false;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          resolved
            ? detail([track(55, "Found")])
            : detail([pendingTrack("u1", "Lost", { artist: "X" })]),
        ),
      ),
      http.get(SEARCH, () =>
        HttpResponse.json(
          trackSearchPage([
            {
              id: 55,
              title: "Found",
              artist: "Real",
              album: "Disc",
              album_id: 3,
              duration_seconds: 180,
            },
          ]),
        ),
      ),
      http.patch(`${BASE}/entries/u1`, async ({ request }) => {
        patchBody = await request.json();
        resolved = true;
        return HttpResponse.json(detail([track(55, "Found")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Lost");
    await userEvent.click(screen.getByRole("button", { name: /match lost/i }));

    // The picker opens; searching surfaces a library track.
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByRole("textbox"), "Found");
    const pick = await within(dialog).findByRole("button", {
      name: /select found/i,
    });
    await userEvent.click(pick);

    // The entry is PATCHed to the picked library item id…
    await waitFor(() => expect(patchBody).toEqual({ item_id: 55 }));
    // …and the detail cache swaps to the resolved track.
    expect(await screen.findByText("Found")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByText("Lost")).not.toBeInTheDocument(),
    );
  });

  test("syncs to plex, shows the synced state, and announces the real outcome", async () => {
    let synced = false;
    // Realistic timestamps: the playlist was last edited (updated_at) BEFORE its
    // last push (synced_at), so the now-fixed backend reads as "Synced", not
    // "Out of date" (set_plex_state no longer bumps updated_at).
    const okAdmin = {
      admin: {
        rating_key: "777",
        status: "ok",
        missing: 0,
        synced_at: "2026-06-07T01:00:00+00:00",
        error: null,
      },
    };
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? okAdmin : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: okAdmin,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    // Before syncing the owner's ticked row reads "Not synced yet", as a
    // shared account's does.
    expect(screen.getByText("Not synced yet")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    // The polite region announces the derived outcome — not a generic "complete"
    // and not the ambiguous "Not synced".
    expect(await screen.findByText(/plex sync: synced/i)).toBeInTheDocument();
    // And the visible per-playlist status line settles on exactly "Synced".
    expect(await screen.findByText("Synced")).toBeInTheDocument();
  });

  test("points to Settings when sync fails because Plex isn't connected", async () => {
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ detail: "Connect Plex first" }, { status: 409 }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/connect plex in\s*settings\s*first/i);
    expect(screen.getByRole("link", { name: /settings/i })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
  });

  test("shows the target-user picker and saves a selection", async () => {
    let targets: string[] = [];
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        }),
      ),
      http.patch(BASE, async ({ request }) => {
        targets = ((await request.json()) as { target_plex_users: string[] })
          .target_plex_users;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const cb = await screen.findByRole("checkbox", { name: /partner/i });
    await userEvent.click(cb);
    await waitFor(() => expect(targets).toEqual(["7"]));
  });

  test("toggling a target is optimistic and keeps the checkbox enabled", async () => {
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: [],
        }),
      ),
      // The PATCH hangs so we observe the OPTIMISTIC state without a settle/refetch
      // reseeding the local target set.
      http.patch(BASE, async () => {
        await delay("infinite");
        return HttpResponse.json(detail([track(1, "Alpha")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const cb = await screen.findByRole("checkbox", { name: /partner/i });
    expect(cb).not.toBeChecked();
    await userEvent.click(cb);
    // Reflects intent immediately and stays interactive (no shared-pending disable
    // that would strand focus).
    expect(cb).toBeChecked();
    expect(cb).toBeEnabled();
    // A freshly-checked target with no sync state yet reads "Not synced yet".
    expect(await within(listItemOf(cb)).findByText(/not synced yet/i)).toBeInTheDocument();
  });

  test("collapses rapid target toggles into a single PATCH carrying the final set", async () => {
    let patchCount = 0;
    let lastBody: string[] | null = null;
    let targets: string[] = [];
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [
            PARTNER,
            KID,
          ],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        }),
      ),
      http.patch(BASE, async ({ request }) => {
        patchCount += 1;
        lastBody = ((await request.json()) as { target_plex_users: string[] })
          .target_plex_users;
        targets = lastBody;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Load under real timers, then take manual control of the debounce clock.
    // (fireEvent — not userEvent — for the toggles: it uses no timers of its own,
    // so the debounce is the only fake timer in play and we advance it explicitly.)
    const partner = await screen.findByRole("checkbox", { name: /partner/i });
    const kid = screen.getByRole("checkbox", { name: /kid/i });

    vi.useFakeTimers();
    try {
      // Tick two targets on in quick succession, INSIDE the debounce window.
      act(() => void fireEvent.click(partner));
      act(() => void fireEvent.click(kid));
      // Nothing sent yet — the burst is still coalescing behind the debounce.
      expect(patchCount).toBe(0);
      // Cross the debounce ONCE: exactly one PATCH, carrying BOTH ids.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400);
      });
      expect(patchCount).toBe(1);
      expect(new Set(lastBody)).toEqual(new Set(["7", "8"]));
      // Both checkboxes stay checked after the save settles.
      expect(partner).toBeChecked();
      expect(kid).toBeChecked();
    } finally {
      vi.useRealTimers();
    }
  });

  test("a settle landing a subset while a newer toggle is pending doesn't drop the newer target", async () => {
    const patches: string[][] = [];
    let targets: string[] = [];
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [
            PARTNER,
            KID,
          ],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        }),
      ),
      http.patch(BASE, async ({ request }) => {
        const body = ((await request.json()) as { target_plex_users: string[] })
          .target_plex_users;
        patches.push(body);
        targets = body;
        // Hold the response so the second toggle can land while this PATCH is in
        // flight — the out-of-order-race window that used to drop a target.
        await delay(1000);
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: targets,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const partner = await screen.findByRole("checkbox", { name: /partner/i });
    const kid = screen.getByRole("checkbox", { name: /kid/i });

    vi.useFakeTimers();
    try {
      // 1) Tick Partner and let the debounced PATCH #1 ([7]) go in flight.
      act(() => void fireEvent.click(partner));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400);
      });
      expect(patches).toEqual([["7"]]);
      // 2) Tick Kid WHILE PATCH #1 is still in flight (single-flight defers it).
      act(() => void fireEvent.click(kid));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400);
      });
      // Still only the first PATCH — the second is held behind single-flight.
      expect(patches).toEqual([["7"]]);
      // 3) Let PATCH #1 settle. Its refetch reports the SUBSET [7]; the reseed
      //    must NOT revert Kid (a newer, not-yet-persisted change).
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(kid).toBeChecked();
      // 4) Convergence fires PATCH #2 with the full desired set; let it settle.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(patches).toEqual([["7"], ["7", "8"]]);
      expect(partner).toBeChecked();
      expect(kid).toBeChecked();
    } finally {
      vi.useRealTimers();
    }
  });

  test("a checked target with no sync state reads 'Not synced yet'", async () => {
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          plex: {}, // no per-target bookkeeping recorded yet
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const partner = await screen.findByRole("checkbox", { name: /partner/i });
    expect(partner).toBeChecked();
    expect(await within(listItemOf(partner)).findByText(/not synced yet/i)).toBeInTheDocument();
  });

  test("points the picker at Settings when Plex isn't configured (409)", async () => {
    server.use(
      http.get(USERS, () => new HttpResponse(null, { status: 409 })),
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    expect(
      await screen.findByText(/choose who gets this playlist/i),
    ).toBeInTheDocument();
    // The generic "couldn't load" copy is NOT shown for a 409.
    expect(
      screen.queryByText(/couldn.t load plex accounts/i),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /settings/i })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
  });

  test("offers Retry in the picker when Plex accounts fail to load (non-409)", async () => {
    let calls = 0;
    server.use(
      http.get(USERS, () => {
        calls += 1;
        return calls === 1
          ? new HttpResponse(null, { status: 500 })
          : HttpResponse.json({
              users: [PARTNER],
            });
      }),
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    expect(
      await screen.findByText(/couldn.t load plex accounts/i),
    ).toBeInTheDocument();
    // Not the 409 "configure Plex" copy.
    expect(
      screen.queryByText(/choose who gets this playlist/i),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(
      await screen.findByRole("checkbox", { name: /partner/i }),
    ).toBeInTheDocument();
  });

  test("per-target sync status names the owner and a user", async () => {
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [OWNER, PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          plex: {
            admin: {
              rating_key: "1",
              status: "ok",
              missing: 0,
              synced_at: "2026-06-07T01:00:00+00:00",
              error: null,
            },
            "7": {
              rating_key: "2",
              status: "partial",
              missing: 1,
              // The wire always carries this (Pydantic default), so the fixture
              // does too — the status label reads its length.
              missing_tracks: [
                {
                  item_id: 1,
                  title: "Alpha",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-06-07T01:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The owner is a ticked checkbox row like the others, FIRST, under the name
    // the API gives — and only once: no fixed "You (admin)" row beside it.
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(owner).toBeChecked();
    const boxes = screen.getAllByRole("checkbox");
    expect(boxes.map((box) => box.getAttribute("aria-label"))).toEqual(["Elienop", "Partner"]);
    expect(screen.queryByText(/you \(admin\)/i)).toBeNull();
    expect(within(listItemOf(owner)).getByText("Synced")).toBeInTheDocument();
    const partner = screen.getByRole("checkbox", { name: "Partner" });
    expect(within(listItemOf(partner)).getByText("1 not in Plex")).toBeInTheDocument();
  });

  // ---- The owner's own account is optional (`sync_to_owner`) ----

  /** A recorded `ok` copy on one account. */
  const OK_COPY = {
    rating_key: "1",
    status: "ok",
    missing: 0,
    missing_tracks: [],
    synced_at: "2026-06-07T01:00:00+00:00",
    error: null,
  };

  type PatchBody = { target_plex_users?: string[]; sync_to_owner?: boolean | null };

  /** Serve the playlist and record every PATCH body, answering each with the
   * record it would write. */
  function serveTargets(
    initial: { target_plex_users: string[]; sync_to_owner: boolean; plex?: object },
    users: Array<ReturnType<typeof plexUser>> = [OWNER, PARTNER],
  ) {
    const patches: PatchBody[] = [];
    let record = { ...detail([track(1, "Alpha")]), plex: {}, ...initial };
    server.use(
      http.get(USERS, () => HttpResponse.json({ users })),
      http.get(BASE, () => HttpResponse.json(record)),
      http.patch(BASE, async ({ request }) => {
        const body = (await request.json()) as PatchBody;
        patches.push(body);
        record = {
          ...record,
          ...(body.target_plex_users ? { target_plex_users: body.target_plex_users } : {}),
          ...(typeof body.sync_to_owner === "boolean"
            ? { sync_to_owner: body.sync_to_owner }
            : {}),
        };
        return HttpResponse.json(record);
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    return patches;
  }

  test("unticking the owner saves sync_to_owner and never sends 'admin' as a user", async () => {
    const patches = serveTargets({
      target_plex_users: ["7"],
      sync_to_owner: true,
      plex: { admin: OK_COPY, "7": OK_COPY },
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(owner).toBeChecked();

    await userEvent.click(owner);
    expect(owner).not.toBeChecked();
    await waitFor(() =>
      expect(patches).toEqual([{ target_plex_users: ["7"], sync_to_owner: false }]),
    );
    // Ticking it back saves it back, still as the flag.
    await userEvent.click(owner);
    await waitFor(() => expect(patches).toHaveLength(2));
    expect(patches[1]).toEqual({ target_plex_users: ["7"], sync_to_owner: true });
    expect(patches.flatMap((body) => body.target_plex_users ?? [])).not.toContain("admin");
  });

  test("a shared account's toggle keeps the owner's tick as it is", async () => {
    // The owner's box was not touched, so its flag is left out (the server
    // keeps its value) — never sent as false.
    const patches = serveTargets({ target_plex_users: [], sync_to_owner: true });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Partner" }));
    await waitFor(() => expect(patches).toEqual([{ target_plex_users: ["7"] }]));
    expect(screen.getByRole("checkbox", { name: "Elienop" })).toBeChecked();
  });

  test("an unticked account that still has a copy says the next sync removes it", async () => {
    serveTargets({
      target_plex_users: [],
      sync_to_owner: false,
      plex: { admin: OK_COPY, "7": OK_COPY },
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(owner).not.toBeChecked();
    expect(within(listItemOf(owner)).getByText("Next sync removes its copy")).toBeInTheDocument();
    const partner = screen.getByRole("checkbox", { name: "Partner" });
    expect(within(listItemOf(partner)).getByText("Next sync removes its copy")).toBeInTheDocument();
    // Ticking one back shows its status again instead.
    await userEvent.click(owner);
    expect(within(listItemOf(owner)).getByText("Synced")).toBeInTheDocument();
  });

  test("unticking an account with a copy says so aloud", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: true, plex: { admin: OK_COPY } });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Elienop" }));
    const region = document.querySelector('[aria-live="polite"]');
    expect(words(region?.textContent ?? "")).toBe(
      "Unticked Elienop. Next sync removes its copy",
    );
  });

  test("an unticked account with no copy shows nothing beside it", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: true, plex: { admin: OK_COPY } });
    const partner = await screen.findByRole("checkbox", { name: "Partner" });
    expect(within(listItemOf(partner)).queryByText(/removed|synced/i)).toBeNull();
  });

  test.each([
    {
      what: "fails to load",
      answer: () => new HttpResponse(null, { status: 500 }),
      settled: /couldn.t load plex accounts/i,
    },
    {
      what: "says Plex isn't connected",
      answer: () => new HttpResponse(null, { status: 409 }),
      settled: /choose who gets this playlist/i,
    },
    {
      what: "is still loading",
      answer: async () => {
        await delay("infinite");
        return HttpResponse.json({ users: [] });
      },
      settled: null,
    },
  ])("when the account list $what, the owner's row stays, ticked as saved", async ({
    answer,
    settled,
  }) => {
    const patches: unknown[] = [];
    server.use(
      http.get(USERS, answer),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          sync_to_owner: true,
          plex: { admin: OK_COPY },
        }),
      ),
      http.patch(BASE, async ({ request }) => {
        patches.push(await request.json());
        return HttpResponse.json(detail([track(1, "Alpha")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    // Asserted once the list has answered, not merely while it is in flight.
    if (settled) {
      expect(await screen.findByText(settled)).toBeInTheDocument();
    }
    const owner = await screen.findByRole("checkbox", { name: "Your account" });
    expect(owner).toBeChecked();
    expect(within(listItemOf(owner)).getByText("Synced")).toBeInTheDocument();
    // Past the save debounce: nothing was saved on the list's account, so no
    // `sync_to_owner: false` can have gone out to delete the owner's copy.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 500));
    });
    expect(patches).toEqual([]);
  });

  test("with the owner unticked, the account list failing does not tick it", async () => {
    server.use(
      http.get(USERS, () => new HttpResponse(null, { status: 500 })),
      http.get(BASE, () =>
        HttpResponse.json({ ...detail([track(1, "Alpha")]), sync_to_owner: false }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Once the list HAS failed, not merely while it loads.
    expect(await screen.findByText(/couldn.t load plex accounts/i)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Your account" })).not.toBeChecked();
  });

  test("with nothing ticked and no copy left, Sync is disabled and says why", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: {} });
    await screen.findByRole("checkbox", { name: "Elienop" });
    const syncButton = screen.getByRole("button", { name: /sync to plex/i });
    expect(syncButton).toBeDisabled();
    expect(syncButton).toHaveAccessibleDescription("Tick an account to sync.");
    expect(screen.getByText("Tick an account to sync.")).toBeVisible();
    // Ticking any account drops the reason at once; Sync comes back once the
    // tick is saved (it never syncs ticks the server has not got).
    await userEvent.click(screen.getByRole("checkbox", { name: "Partner" }));
    expect(screen.queryByText("Tick an account to sync.")).toBeNull();
    await waitFor(() => expect(syncButton).toBeEnabled());
  });

  test("unticking the last account with no copy anywhere disables Sync at once", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: true, plex: {} });
    const syncButton = await screen.findByRole("button", { name: /sync to plex/i });
    expect(syncButton).toBeEnabled();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Elienop" }));
    expect(syncButton).toBeDisabled();
  });

  test("with nothing ticked but copies left, Sync stays on and removes them", async () => {
    let syncs = 0;
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: { admin: OK_COPY } });
    server.use(
      http.post(`${BASE}/sync`, () => {
        syncs += 1;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          sync_to_owner: false,
          plex: {},
        });
      }),
    );
    const syncButton = await screen.findByRole("button", { name: /sync to plex/i });
    await screen.findByRole("checkbox", { name: "Elienop" });
    expect(syncButton).toBeEnabled();
    expect(screen.queryByText("Tick an account to sync.")).toBeNull();
    await userEvent.click(syncButton);
    await waitFor(() => expect(syncs).toBe(1));
    const region = document.querySelector('[aria-live="polite"]');
    await waitFor(() => expect(words(region?.textContent ?? "")).toBe("Plex sync: 1 copy removed"));
  });

  test("with the owner unticked, the sync is announced for the accounts that got it", async () => {
    serveTargets({ target_plex_users: ["7"], sync_to_owner: false, plex: {} });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          sync_to_owner: false,
          plex: { "7": OK_COPY },
        }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: /sync to plex/i }));
    const region = document.querySelector('[aria-live="polite"]');
    await waitFor(() => expect(words(region?.textContent ?? "")).toBe("Plex sync: Synced"));
    expect(screen.queryByText(/not synced to plex/i)).toBeNull();
  });

  test("the nothing-ticked 409 shows the quiet tick hint, never 'Connect Plex'", async () => {
    // The page thought a copy was left (a stale record); the server knew better.
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: { admin: OK_COPY } });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ detail: "Tick a Plex account first." }, { status: 409 }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: /sync to plex/i }));
    // The same words, in the same place, as when the page knows first.
    expect(await screen.findByText("Tick an account to sync.")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/connect plex/i)).toBeNull();
    expect(screen.queryByRole("link", { name: /settings/i })).toBeNull();
  });

  test("a removal that did not land (502) reads as a failed sync", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: { admin: OK_COPY } });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ detail: "Couldn't remove the Plex copy." }, { status: 502 }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: /sync to plex/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t sync to Plex. Try again.");
  });

  test("a failed tick save puts the boxes back to what the server saved", async () => {
    // Saved: owner unticked with a copy. Re-ticking it fails to save; a box
    // left ticked would tell the user the next Sync keeps a copy it deletes.
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER, PARTNER] })),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          sync_to_owner: false,
          plex: { admin: OK_COPY },
        }),
      ),
      http.patch(BASE, () => new HttpResponse(null, { status: 500 })),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(owner);
    expect(owner).toBeChecked();

    expect(await screen.findByText("Couldn’t save the Plex accounts. Try again.")).toBeVisible();
    await waitFor(() => expect(owner).not.toBeChecked());
    expect(within(listItemOf(owner)).getByText("Next sync removes its copy")).toBeInTheDocument();
    // And Sync is back, acting on what the boxes now show.
    expect(screen.getByRole("button", { name: /sync to plex/i })).toBeEnabled();
  });

  /** A server whose first GET answers and every later GET is held, so the
   * settle refetch never lands; PATCHes are recorded, saved, and answered by
   * `patchAnswer` (the n-th PATCH, from 1). */
  function serveHeldRefetch(
    initial: { sync_to_owner: boolean; target_plex_users: string[]; plex?: object },
    patchAnswer: (n: number) => "ok" | "fail",
  ) {
    const patches: PatchBody[] = [];
    let gets = 0;
    let record = { ...detail([track(1, "Alpha")]), plex: {}, ...initial };
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER, PARTNER, KID] })),
      http.get(BASE, async () => {
        gets += 1;
        if (gets > 1) {
          await delay("infinite");
        }
        return HttpResponse.json(record);
      }),
      http.patch(BASE, async ({ request }) => {
        const body = (await request.json()) as PatchBody;
        patches.push(body);
        if (patchAnswer(patches.length) === "fail") {
          return new HttpResponse(null, { status: 500 });
        }
        record = {
          ...record,
          ...(body.target_plex_users ? { target_plex_users: body.target_plex_users } : {}),
          ...(typeof body.sync_to_owner === "boolean"
            ? { sync_to_owner: body.sync_to_owner }
            : {}),
        };
        return HttpResponse.json(record);
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    return { patches, saved: () => record };
  }

  test("a failed follow-up save keeps the owner tick an earlier save landed", async () => {
    // Save 1 re-ticks the owner and lands; save 2 (a user) fails before the
    // refetch arrives. The boxes must show save 1's result, not the page
    // from before it.
    const { patches, saved } = serveHeldRefetch(
      { sync_to_owner: false, target_plex_users: [], plex: { admin: OK_COPY } },
      (n) => (n === 2 ? "fail" : "ok"),
    );
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(owner);
    await waitFor(() => expect(patches).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: /sync to plex/i })).toBeEnabled());

    await userEvent.click(screen.getByRole("checkbox", { name: "Partner" }));
    expect(await screen.findByText("Couldn’t save the Plex accounts. Try again.")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Partner" })).not.toBeChecked());
    expect(owner).toBeChecked();
    expect(saved().sync_to_owner).toBe(true);

    // The next toggle must not carry a stale owner flag back to the server.
    await userEvent.click(screen.getByRole("checkbox", { name: "Kid" }));
    await waitFor(() => expect(patches).toHaveLength(3));
    expect(patches[2].sync_to_owner).not.toBe(false);
    expect(saved().sync_to_owner).toBe(true);
  });

  test("a failed follow-up save keeps the owner untick an earlier save landed", async () => {
    const { patches, saved } = serveHeldRefetch(
      { sync_to_owner: true, target_plex_users: [], plex: { admin: OK_COPY } },
      (n) => (n === 2 ? "fail" : "ok"),
    );
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(owner);
    await waitFor(() => expect(patches).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: /sync to plex/i })).toBeEnabled());

    await userEvent.click(screen.getByRole("checkbox", { name: "Partner" }));
    expect(await screen.findByText("Couldn’t save the Plex accounts. Try again.")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Partner" })).not.toBeChecked());
    // Unticked, as saved: the row says what the next Sync does with the copy,
    // and Sync (on the server's saved state) is what the box says.
    expect(owner).not.toBeChecked();
    expect(within(listItemOf(owner)).getByText("Next sync removes its copy")).toBeInTheDocument();
    expect(saved().sync_to_owner).toBe(false);
    expect(screen.getByRole("button", { name: /sync to plex/i })).toBeEnabled();
  });

  test("a stale page never writes back an owner tick nobody touched here", async () => {
    // Loaded with the owner unticked; another tab ticks it; ticking Partner
    // here must leave the owner flag out of the save.
    const patches = serveTargets({ target_plex_users: [], sync_to_owner: false });
    await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(screen.getByRole("checkbox", { name: "Partner" }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ target_plex_users: ["7"] });
    expect("sync_to_owner" in patches[0]).toBe(false);
  });

  test("ticking the owner back after another tab's untick reached the page saves it", async () => {
    // Loaded ticked; another tab unticks the owner and a refocus refetch shows
    // it here. Ticking it again is a change against what the server now
    // holds, so the save must carry the flag, not leave it out as unchanged.
    const patches: PatchBody[] = [];
    let record = {
      ...detail([track(1, "Alpha")]),
      plex: {},
      target_plex_users: [] as string[],
      sync_to_owner: true,
    };
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER, PARTNER] })),
      http.get(BASE, () => HttpResponse.json(record)),
      http.patch(BASE, async ({ request }) => {
        const body = (await request.json()) as PatchBody;
        patches.push(body);
        return HttpResponse.json({ ...record, ...body });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(owner).toBeChecked();

    record = { ...record, sync_to_owner: false };
    try {
      act(() => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      });
      await waitFor(() => expect(owner).not.toBeChecked());
    } finally {
      focusManager.setFocused(undefined);
    }

    await userEvent.click(owner);
    await waitFor(() =>
      expect(patches).toEqual([{ target_plex_users: [], sync_to_owner: true }]),
    );
  });

  test("the tick hint leaves as soon as an account is ticked, even after a 409", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: { admin: OK_COPY } });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ detail: "Tick a Plex account first." }, { status: 409 }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: /sync to plex/i }));
    expect(await screen.findByText("Tick an account to sync.")).toBeVisible();
    await userEvent.click(screen.getByRole("checkbox", { name: "Partner" }));
    expect(screen.queryByText("Tick an account to sync.")).toBeNull();
  });

  test("a removal-only sync counts only entries that had a copy", async () => {
    serveTargets({
      target_plex_users: [],
      sync_to_owner: false,
      plex: {
        admin: OK_COPY,
        "7": { ...OK_COPY, rating_key: null, status: "failed", error: "No token." },
      },
    });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ ...detail([track(1, "Alpha")]), sync_to_owner: false, plex: {} }),
      ),
    );
    await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(screen.getByRole("button", { name: /sync to plex/i }));
    const region = document.querySelector('[aria-live="polite"]');
    await waitFor(() => expect(words(region?.textContent ?? "")).toBe("Plex sync: 1 copy removed"));
  });

  test("Sync is unavailable while a tick change is unsaved", async () => {
    // Saved: owner unticked with a copy. Syncing before the re-tick is saved
    // would make the server delete the copy under a ticked box.
    serveTargets({ target_plex_users: [], sync_to_owner: false, plex: { admin: OK_COPY } });
    server.use(
      http.patch(BASE, async () => {
        await delay("infinite");
        return HttpResponse.json(detail([track(1, "Alpha")]));
      }),
    );
    const syncButton = await screen.findByRole("button", { name: /sync to plex/i });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(syncButton).toBeEnabled();
    await userEvent.click(owner);
    // Inside the debounce, and then with the save in flight.
    expect(syncButton).toBeDisabled();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 500));
    });
    expect(syncButton).toBeDisabled();
  });

  test("re-ticking the owner during a slow save saves the newer tick too", async () => {
    const patches: PatchBody[] = [];
    let record = { ...detail([track(1, "Alpha")]), sync_to_owner: true };
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER] })),
      http.get(BASE, () => HttpResponse.json(record)),
      http.patch(BASE, async ({ request }) => {
        const body = (await request.json()) as PatchBody;
        patches.push(body);
        record = { ...record, sync_to_owner: body.sync_to_owner === true };
        await delay(1000);
        return HttpResponse.json(record);
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });

    vi.useFakeTimers();
    try {
      act(() => void fireEvent.click(owner));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400);
      });
      expect(patches).toHaveLength(1);
      // Tick it back while the first save is still in flight: same shared
      // list, different owner flag.
      act(() => void fireEvent.click(owner));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2500);
      });
      expect(patches.map((body) => body.sync_to_owner)).toEqual([false, true]);
      expect(owner).toBeChecked();
    } finally {
      vi.useRealTimers();
    }
  });

  test("an owner tick changed elsewhere (another tab) shows on the next refetch", async () => {
    let record = { ...detail([track(1, "Alpha")]), sync_to_owner: true };
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER] })),
      http.get(BASE, () => HttpResponse.json(record)),
      http.patch(BASE, async ({ request }) => {
        const body = (await request.json()) as { name?: string };
        record = { ...record, name: body.name ?? record.name };
        return HttpResponse.json(record);
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const owner = await screen.findByRole("checkbox", { name: "Elienop" });
    expect(owner).toBeChecked();

    // Another tab unticks the owner; a rename here refetches the playlist,
    // whose shared-account list is unchanged (the same reference after
    // TanStack's structural sharing), so only the owner field moved.
    record = { ...record, sync_to_owner: false };
    await userEvent.click(screen.getByRole("button", { name: "Edit name" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Playlist name" }), "!");
    await userEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(owner).not.toBeChecked());
  });

  test("an account with a recorded entry but no ratingKey still has something to sync", async () => {
    // The server de-targets every recorded entry, not only those with a copy
    // key, so this sync is a removal the server accepts.
    serveTargets({
      target_plex_users: [],
      sync_to_owner: false,
      plex: { "7": { ...OK_COPY, rating_key: null, status: "failed", error: "No token." } },
    });
    await screen.findByRole("checkbox", { name: "Elienop" });
    expect(screen.getByRole("button", { name: /sync to plex/i })).toBeEnabled();
    expect(screen.queryByText("Tick an account to sync.")).toBeNull();
  });

  test("a removal-only sync counts the copies it removed", async () => {
    serveTargets({
      target_plex_users: [],
      sync_to_owner: false,
      plex: { admin: OK_COPY, "7": OK_COPY },
    });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({ ...detail([track(1, "Alpha")]), sync_to_owner: false, plex: {} }),
      ),
    );
    await screen.findByRole("checkbox", { name: "Elienop" });
    await userEvent.click(screen.getByRole("button", { name: /sync to plex/i }));
    const region = document.querySelector('[aria-live="polite"]');
    await waitFor(() =>
      expect(words(region?.textContent ?? "")).toBe("Plex sync: 2 copies removed"),
    );
  });

  test("with the owner unticked, the sync announcement keeps the detail wording", async () => {
    serveTargets({ target_plex_users: ["7"], sync_to_owner: false, plex: {} });
    server.use(
      http.post(`${BASE}/sync`, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          sync_to_owner: false,
          plex: {
            "7": {
              ...OK_COPY,
              status: "partial",
              missing: 1,
              missing_tracks: [
                { item_id: 1, title: "Alpha", albumartist: "A", album: "B", reason: "not_found" },
              ],
            },
          },
        }),
      ),
    );
    await screen.findByRole("checkbox", { name: "Partner" });
    await userEvent.click(screen.getByRole("button", { name: /sync to plex/i }));
    const region = document.querySelector('[aria-live="polite"]');
    // The detail wire knows the miss is an absence; the list wire's
    // "not on the Plex copy" would be vaguer than what the page knows.
    await waitFor(() => expect(words(region?.textContent ?? "")).toBe("Plex sync: 1 not in Plex"));
  });

  test("the fallback owner name is lowercased inside the announcement", async () => {
    server.use(
      http.get(USERS, () => new HttpResponse(null, { status: 500 })),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          sync_to_owner: true,
          plex: { admin: OK_COPY },
        }),
      ),
      http.patch(BASE, async () => {
        await delay("infinite");
        return HttpResponse.json(detail([track(1, "Alpha")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await userEvent.click(await screen.findByRole("checkbox", { name: "Your account" }));
    const region = document.querySelector('[aria-live="polite"]');
    expect(words(region?.textContent ?? "")).toBe(
      "Unticked your account. Next sync removes its copy",
    );
  });

  test("each account's box is described by its row's status", async () => {
    serveTargets({ target_plex_users: [], sync_to_owner: true, plex: { admin: OK_COPY, "7": OK_COPY } });
    expect(await screen.findByRole("checkbox", { name: "Elienop" })).toHaveAccessibleDescription(
      "Synced",
    );
    expect(screen.getByRole("checkbox", { name: "Partner" })).toHaveAccessibleDescription(
      "Next sync removes its copy",
    );
  });

  test("a long account name wraps beside its box instead of widening the page", async () => {
    // jsdom has no layout, so the classes that do it are what is pinned.
    serveTargets({ target_plex_users: [], sync_to_owner: true }, [
      OWNER,
      plexUser("7", "x".repeat(80)),
    ]);
    const box = await screen.findByRole("checkbox", { name: "x".repeat(80) });
    const name = within(listItemOf(box)).getByText("x".repeat(80));
    expect(name).toHaveClass("wrap-anywhere");
    expect(box.closest("label")).toHaveClass("min-w-0", "cursor-pointer", "items-start");
    expect(listItemOf(box)).toHaveClass("items-start");
  });

  test("marks the rows Plex could not find, with the reason", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([
            track(11, "Found"),
            track(12, "Lost"),
            track(13, "Twins"),
          ]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 2,
              missing_tracks: [
                {
                  item_id: 12,
                  title: "Lost",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
                {
                  item_id: 13,
                  title: "Twins",
                  albumartist: "A",
                  album: "B",
                  reason: "ambiguous",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const badges = await screen.findAllByText("Not in Plex");
    expect(badges).toHaveLength(2);
    // Each flagged row carries ITS OWN reason — the two reasons are different
    // remedies (nothing matched vs. several matched), so a shared generic
    // wording would be a lie on one of them. Sighted hover reads the `title`…
    const lost = within(screen.getByRole("row", { name: /Lost/ }));
    const twins = within(screen.getByRole("row", { name: /Twins/ }));
    expect(lost.getByText("Not in Plex")).toHaveAttribute(
      "title",
      "Plex has no track with this file, and nothing matched by its tags. Check the file is in your Plex library, then sync again.",
    );
    expect(twins.getByText("Not in Plex")).toHaveAttribute(
      "title",
      "Several Plex tracks matched this track's tags, and none has its file, so MusicDrop won't guess which one. Sort out the copies in Plex, then sync again.",
    );
    // …and assistive tech gets the same reason as real text, because `title` on
    // a Badge's generic <span> is not reliably announced.
    expect(
      lost.getByText(
        "Not in Plex: Plex has no track with this file, and nothing matched by its tags. Check the file is in your Plex library, then sync again.",
      ),
    ).toBeInTheDocument();
    expect(
      twins.getByText(
        "Not in Plex: Several Plex tracks matched this track's tags, and none has its file, so MusicDrop won't guess which one. Sort out the copies in Plex, then sync again.",
      ),
    ).toBeInTheDocument();
    // …and the row Plex DID place stays unmarked.
    expect(
      within(screen.getByRole("row", { name: /Found/ })).queryByText(
        "Not in Plex",
      ),
    ).toBeNull();
  });

  test("the title cell wraps, so a badge can't widen the row past a phone", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(12, "Lost")]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 1,
              missing_tracks: [
                {
                  item_id: 12,
                  title: "Lost",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // A TRIPWIRE, not a measurement: the real invariant is "at 375px no row
    // action sits outside the table container's visible box", and jsdom has no
    // layout engine to check it. It was verified in a browser (with badges the
    // container measures scrollWidth === clientWidth === 327, identical to the
    // no-badge control; without the wrap it was 357 vs 327 and every Remove
    // button sat outside). The badges are shrink-0, so this class is what keeps
    // the Title column's min-content small — pinned so a refactor can't drop it
    // silently.
    const badge = await screen.findByText("Not in Plex");
    expect(badge.parentElement).toHaveClass("flex-wrap");
  });

  test("marks both rows when one library item sits in the playlist twice", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([
            track(11, "Found"),
            { ...track(12, "Lost"), uid: "u12a" },
            { ...track(12, "Lost"), uid: "u12b" },
          ]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 1,
              missing_tracks: [
                {
                  item_id: 12,
                  title: "Lost",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The resolve is per LIBRARY ITEM, so both rows for item 12 are missing —
    // which is why the miss map is keyed by item id and not by row uid (one
    // entry, two badges).
    expect(await screen.findAllByText("Not in Plex")).toHaveLength(2);
  });

  /** The tooltip/sr-only sentence for a repeat the Plex copy holds once. It
   * states the OUTCOME and nothing else: the server answers 200 whether it
   * refused the second row or swallowed it, so no client may name a cause. */
  const DUP_TITLE =
    "This playlist lists this track more than once, and the Plex copy keeps a single row for it. " +
    "MusicDrop can't make Plex hold a second row; remove the repeat from this playlist to stop it being reported.";

  /** A `partial` admin state whose misses are the ones given. */
  function partialAdminWith(
    missing: number,
    misses: Array<{ item_id: number; reason: string; title?: string }>,
  ) {
    return {
      admin: {
        rating_key: "500",
        status: "partial",
        missing,
        missing_tracks: misses.map((miss) => ({
          title: "T",
          albumartist: "A",
          album: "B",
          ...miss,
        })),
        synced_at: "2026-08-15T10:00:00+00:00",
        error: null,
      },
    };
  }

  test("a repeat Plex holds once reads as present, on both of its rows", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([
            track(11, "Found"),
            { ...track(12, "Twice"), uid: "u12a" },
            { ...track(12, "Twice"), uid: "u12b" },
          ]),
          plex: partialAdminWith(1, [
            { item_id: 12, title: "Twice", reason: "duplicate_collapsed" },
          ]),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    // The whole point: this track IS on Plex and the user can play it, so
    // nothing on the row may say it is missing — a badge caught lying here is a
    // badge nobody trusts on the rows where "Not in Plex" is true.
    const badges = await screen.findAllByText("In Plex once");
    expect(badges).toHaveLength(2);
    expect(screen.queryByText(/not in plex/i)).toBeNull();
    // The reason travels as a `title` for sighted hover…
    expect(badges[0]).toHaveAttribute("title", DUP_TITLE);
    // …and as real text for assistive tech, on BOTH rows of the doubled item —
    // the misses are keyed by library item, so the row whose copy Plex DID keep
    // wears the badge too. The sentence is about the track, not "this row", so
    // it stays true on either one.
    const rows = screen.getAllByRole("row", { name: /Twice/ });
    expect(rows).toHaveLength(2);
    for (const row of rows) {
      const carrier = within(row).getByText(`In Plex once: ${DUP_TITLE}`);
      // Read exactly, not through the query's whitespace normalizer: the label
      // and the reason are two JSX expressions with the separator between them,
      // and the normalizer would forgive a doubled or stray space at the seam.
      expect(carrier.textContent).toBe(`In Plex once: ${DUP_TITLE}`);
    }
    // The track Plex placed normally stays unmarked.
    expect(
      within(screen.getByRole("row", { name: /Found/ })).queryByText(/plex/i),
    ).toBeNull();
  });

  test("offers Match… for a track Plex hasn't got, but not for a repeat it holds", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([
            track(11, "Lost"),
            { ...track(12, "Twice"), uid: "u12a" },
            { ...track(12, "Twice"), uid: "u12b" },
          ]),
          plex: partialAdminWith(2, [
            { item_id: 11, title: "Lost", reason: "not_found" },
            { item_id: 12, title: "Twice", reason: "duplicate_collapsed" },
          ]),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    // Re-pointing the row is the remedy for a track Plex couldn't find…
    expect(
      await screen.findByRole("button", { name: "Match Lost" }),
    ).toBeInTheDocument();
    // …and fixes nothing for a repeat: that row matched, and its track is on
    // Plex. Offering it there would advertise a remedy that cannot work — the
    // only thing that changes the report is removing the repeat, which every
    // row already offers.
    expect(screen.queryByRole("button", { name: "Match Twice" })).toBeNull();
  });

  /** The tooltip/sr-only sentence for a row whose only Plex candidates were
   * already taken by a sibling row. It names the CLAIM and sends the user to
   * add the missing file — never to "check the file is in your Plex library",
   * which is the one place the answer cannot be: Plex HAS the recording. */
  const CLAIMED_TITLE =
    "Every Plex track matching this track's tags was already matched to a " +
    "different track in this playlist, and reusing one would put the same " +
    "recording in twice. Add this track's own file to your Plex library, then " +
    "sync again.";

  test("a claimed-away row reads as absent, and its reason names the claim", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(11, "Taken"), track(12, "Twice")]),
          plex: partialAdminWith(2, [
            { item_id: 11, title: "Taken", reason: "claimed_by_other_track" },
            { item_id: 12, title: "Twice", reason: "duplicate_collapsed" },
          ]),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    const taken = within(await screen.findByRole("row", { name: /Taken/ }));
    // A LOOKALIKE is on Plex; this track still isn't — so the badge states the
    // absence and only the reason explains why it happened. `Record<
    // PlexMissReason, string>` makes the compiler demand the KEY and say
    // nothing at all about the VALUE, so the words are pinned here or nowhere:
    // "In Plex once" on this row would be the badge lying about a track the
    // user cannot play.
    expect(taken.getByText("Not in Plex")).toHaveAttribute(
      "title",
      CLAIMED_TITLE,
    );
    expect(taken.queryByText(/in plex once/i)).toBeNull();
    // The same reason as real text, because `title` on a Badge's generic <span>
    // is not reliably announced. Read exactly, not through the query's
    // whitespace normalizer, so a doubled or missing space at the label/reason
    // seam still fails.
    const carrier = taken.getByText(`Not in Plex: ${CLAIMED_TITLE}`);
    expect(carrier.textContent).toBe(`Not in Plex: ${CLAIMED_TITLE}`);
    // …and it is treated as an ABSENCE end to end, not as the repeat Plex
    // holds: re-pointing this row at the right Plex track is a remedy that can
    // work, which is exactly why the collapsed-duplicate row beside it — the
    // one branch that reads a miss as present — is offered nothing.
    expect(
      screen.getByRole("button", { name: "Match Taken" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Match Twice" })).toBeNull();
  });

  test("does not stack the Plex badge on a row whose library item is gone", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(12, "Lost", false)]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 1,
              missing_tracks: [
                {
                  item_id: 12,
                  title: "Lost",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Once the beets item is gone the row already says so; a Plex miss on top
    // is noise about the smaller of the two problems.
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument();
    expect(screen.queryByText("Not in Plex")).toBeNull();
  });

  /** A `partial` admin state carrying `marked` miss identities out of `missing`
   * total — the shape the cap (MISSING_TRACKS_CAP = 200) produces on a very
   * lossy sync. */
  function partialAdmin(missing: number, marked: number) {
    return partialAdminWith(
      missing,
      Array.from({ length: marked }, (_, i) => ({
        item_id: 1000 + i,
        title: `T${i}`,
        reason: "not_found",
      })),
    );
  }

  test("says how many misses are marked when the identity list is capped", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdmin(350, 200),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Only 200 rows can wear a badge, so the count alone would let the other
    // 150 unbadged rows read as fine. The 350 are NOT called absent: the
    // reasons are known only for the marked ones, and the server appends
    // collapsed duplicates after the absences, so truncation hides them first
    // and the visible slice reads all-absent exactly when it isn't. The one
    // wording true of both kinds is used instead.
    expect(
      await screen.findByText("350 not on the Plex copy; first 200 marked"),
    ).toBeInTheDocument();
  });

  test("a capped list carrying a repeat still doesn't call the total absent", async () => {
    const misses = [
      ...Array.from({ length: 199 }, (_, i) => ({
        item_id: 1000 + i,
        reason: "not_found",
      })),
      { item_id: 2000, reason: "duplicate_collapsed" },
    ];
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdminWith(210, misses),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // 210 misses, 200 carried: at least one is a track Plex HAS, and the ten it
    // couldn't carry are unclassified. Neither number can be stated, so the
    // total says only what is true of every miss.
    expect(
      await screen.findByText("210 not on the Plex copy; first 200 marked"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/not in plex/i)).toBeNull();
  });

  test("keeps the plain count when every miss is marked", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdmin(2, 2),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The common case: every miss has a badge, so there is nothing to qualify.
    expect(await screen.findByText("2 not in Plex")).toBeInTheDocument();
  });

  test("says none are marked when the state carries no miss identities", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdmin(3, 0),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // A target last synced before the identities existed carries none (the cap
    // truncates to 200, never to 0), and one re-sync is what fixes it. Such a
    // record predates collapsed duplicates as well — the sync that can report
    // one always writes identities — so this arm can still name absence.
    expect(
      await screen.findByText("3 not in Plex; re-sync to see which"),
    ).toBeInTheDocument();
  });

  test("a sync short only of repeats is not reported as tracks missing from Plex", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdminWith(2, [
            { item_id: 24, reason: "duplicate_collapsed" },
            { item_id: 169, reason: "duplicate_collapsed" },
          ]),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The live shape this fix serves: a playlist listing two of its tracks
    // twice, on a server that keeps one row of each. Both tracks are on Plex,
    // so "2 not in Plex" would be the row badge's lie one level up.
    expect(
      await screen.findByText("2 duplicate rows; Plex keeps one of each"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/not in plex/i)).toBeNull();
  });

  test("counts absences and repeats apart when the sync had both", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: partialAdminWith(2, [
            { item_id: 7, reason: "not_found" },
            { item_id: 24, reason: "duplicate_collapsed" },
          ]),
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Two misses, two different pieces of news — one track to go and find, one
    // repeat to remove — so the total is never the number the user reads.
    expect(
      await screen.findByText(
        "1 not in Plex; 1 duplicate row; Plex keeps one of each",
      ),
    ).toBeInTheDocument();
  });

  test("says the Plex copy was left alone when nothing resolved but a copy exists", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: {
            admin: {
              rating_key: "500",
              status: "empty",
              missing: 3,
              missing_tracks: [],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    expect(
      await screen.findByText("No matching tracks; Plex copy left as is"),
    ).toBeInTheDocument();
  });

  // ---- A Plex share that hides tracks from one account (`not_shared`) ----

  const GEORGE = plexUser("7", "George", { home: false });
  const JAMALE = plexUser("8", "Jamale", { home: false });

  /** One target's recorded state. `matched_by` defaults to a non-zero tally,
   * the shape every target that went through carries (one shared resolve). */
  function targetState(
    status: string,
    missing: number,
    misses: Array<{ item_id: number; reason: string }>,
    extra: Record<string, unknown> = {},
  ) {
    return {
      rating_key: "900",
      status,
      missing,
      missing_tracks: misses.map((miss) => ({
        title: "T",
        albumartist: "A",
        album: "B",
        ...miss,
      })),
      matched_by: { path: 3, artist_title: 0, album_length: 0 },
      synced_at: "2026-12-07T10:00:00+00:00",
      error: null,
      ...extra,
    };
  }

  const OK = targetState("ok", 0, []);

  /** The chip around its visible words: a Badge-styled button. The words sit in
   * a truncating span inside it, so the description and the width cap live one
   * level up. */
  function badgeOf(words: HTMLElement): HTMLElement {
    const chip = words.closest<HTMLElement>("button");
    if (!chip) throw new Error("chip words outside a button");
    return chip;
  }

  /** The chip's described reason for a track hidden from George alone. */
  const GEORGE_TITLE =
    "George's Plex share hides this track's album. Change the album's labels or the share in Plex.";

  function renderShared(
    plex: Record<string, unknown>,
    {
      targets = ["7", "8"],
      tracks = [track(11, "Visible"), track(12, "Hidden")],
      users = [GEORGE, JAMALE],
    }: {
      targets?: string[];
      tracks?: Array<Record<string, unknown>>;
      users?: Array<ReturnType<typeof plexUser>>;
    } = {},
  ) {
    server.use(
      http.get(USERS, () => HttpResponse.json({ users })),
      http.get(BASE, () =>
        HttpResponse.json({ ...detail(tracks), target_plex_users: targets, plex }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
  }

  /** The status line next to one account's checkbox. */
  async function accountStatus(name: string) {
    const box = await screen.findByRole("checkbox", { name });
    const item = box.closest("li");
    if (!item) throw new Error(`no list item for ${name}`);
    return item;
  }

  test("a track one account's share hides reads as not shared, never as not in Plex", async () => {
    renderShared({
      admin: OK,
      "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      "8": OK,
    });

    // The account's line names the share, not an absence…
    expect(
      within(await accountStatus("George")).getByText("1 not shared"),
    ).toBeInTheDocument();
    expect(within(await accountStatus("Jamale")).getByText("Synced")).toBeInTheDocument();
    // …and the row says WHO cannot see it, with the remedy as its reason.
    const hidden = within(screen.getByRole("row", { name: /Hidden/ }));
    // A screen reader hears the words as the chip's name and the reason as
    // its description.
    expect(
      hidden.getByRole("button", { name: "Not shared with George", description: GEORGE_TITLE }),
    ).toBe(badgeOf(hidden.getByText("Not shared with George")));
    expect(screen.queryByText(/not in plex/i)).toBeNull();
    // Re-pointing the row cannot change a share, so it is not offered.
    expect(screen.queryByRole("button", { name: "Match Hidden" })).toBeNull();
    // The row the share lets through stays unmarked.
    expect(
      within(screen.getByRole("row", { name: /Visible/ })).queryByText(/shared/i),
    ).toBeNull();
  });

  test("an account's line counts hidden tracks apart from tracks Plex hasn't got", async () => {
    renderShared({
      admin: targetState("partial", 1, [{ item_id: 11, reason: "not_found" }]),
      "7": targetState("partial", 2, [
        { item_id: 11, reason: "not_found" },
        { item_id: 12, reason: "not_shared" },
      ]),
      "8": targetState("partial", 1, [{ item_id: 11, reason: "not_found" }]),
    });

    expect(
      within(await accountStatus("George")).getByText("1 not in Plex; 1 not shared"),
    ).toBeInTheDocument();
    expect(
      within(await accountStatus("Jamale")).getByText("1 not in Plex"),
    ).toBeInTheDocument();
    // The shared absence keeps its own badge and its remedy…
    const visible = within(screen.getByRole("row", { name: /Visible/ }));
    expect(visible.getByText("Not in Plex")).toBeInTheDocument();
    expect(visible.getByRole("button", { name: "Match Visible" })).toBeInTheDocument();
    // …and the hidden row wears only the sharing chip.
    const hidden = within(screen.getByRole("row", { name: /Hidden/ }));
    expect(hidden.getByText("Not shared with George")).toBeInTheDocument();
    expect(hidden.queryByText("Not in Plex")).toBeNull();
  });

  test("an account's line names hidden tracks and repeats apart", async () => {
    renderShared({
      admin: targetState("partial", 1, [{ item_id: 13, reason: "duplicate_collapsed" }]),
      "7": targetState("partial", 2, [
        { item_id: 12, reason: "not_shared" },
        { item_id: 13, reason: "duplicate_collapsed" },
      ]),
      "8": targetState("partial", 1, [{ item_id: 13, reason: "duplicate_collapsed" }]),
    });

    expect(
      within(await accountStatus("George")).getByText(
        "1 not shared; 1 duplicate row; Plex keeps one of each",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/not in plex/i)).toBeNull();
  });

  test("a capped list carrying hidden tracks keeps the wording true of every kind", async () => {
    const misses = [
      ...Array.from({ length: 150 }, (_, i) => ({ item_id: 1000 + i, reason: "not_shared" })),
      ...Array.from({ length: 50 }, (_, i) => ({ item_id: 2000 + i, reason: "not_found" })),
    ];
    renderShared({
      admin: targetState("partial", 50, misses.slice(150)),
      "7": targetState("partial", 260, misses),
      "8": targetState("partial", 50, misses.slice(150)),
    });

    expect(
      within(await accountStatus("George")).getByText(
        "260 not on the Plex copy; first 200 marked",
      ),
    ).toBeInTheDocument();
  });

  /** The shared resolution's tally for `n` matches, all by file. Every account
   * carries it unfiltered, so the empty-state fixtures below state it. */
  function tally(n: number) {
    return { matched_by: { path: n, artist_title: 0, album_length: 0 } };
  }

  test("an account whose share hides every matched track isn't told nothing matched", async () => {
    // Two matches, both hidden: the tally equals the miss count.
    renderShared({
      admin: targetState("ok", 0, [], tally(2)),
      "7": targetState(
        "empty",
        2,
        [
          { item_id: 11, reason: "not_shared" },
          { item_id: 12, reason: "not_shared" },
        ],
        tally(2),
      ),
      "8": targetState("ok", 0, [], tally(2)),
    });

    expect(
      within(await accountStatus("George")).getByText("None shared; Plex copy left as is"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/no matching tracks/i)).toBeNull();
    expect(screen.getAllByText("Not shared with George")).toHaveLength(2);
  });

  test("an empty sync mixing hidden tracks with ones Plex lacks says only that nothing was sent", async () => {
    // One track Plex hasn't got, one the share hides, no copy yet: a match
    // existed, so "No matching tracks" would be false, and "None shared" would
    // drop the absence. "Nothing sent" is true of both.
    renderShared({
      admin: targetState("partial", 1, [{ item_id: 11, reason: "not_found" }], tally(1)),
      "7": targetState(
        "empty",
        2,
        [
          { item_id: 11, reason: "not_found" },
          { item_id: 12, reason: "not_shared" },
        ],
        { ...tally(1), rating_key: null },
      ),
      "8": targetState("partial", 1, [{ item_id: 11, reason: "not_found" }], tally(1)),
    });

    expect(
      within(await accountStatus("George")).getByText("Nothing sent to Plex"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/none shared|no matching tracks/i)).toBeNull();
  });

  test("an all-hidden empty sync whose list is capped is still read off the tally", async () => {
    // 250 hidden matches, 200 carried. The server lists matcher misses BEFORE
    // `not_shared`, so a carried slice that is all hidden means there were no
    // matcher misses at all — and the tally (250 = missing) says so on its own.
    renderShared({
      admin: targetState("ok", 0, [], tally(250)),
      "7": targetState(
        "empty",
        250,
        Array.from({ length: 200 }, (_, i) => ({ item_id: 1000 + i, reason: "not_shared" })),
        tally(250),
      ),
      "8": targetState("ok", 0, [], tally(250)),
    });

    expect(
      within(await accountStatus("George")).getByText("None shared; Plex copy left as is"),
    ).toBeInTheDocument();
  });

  test("an account whose empty sync matched nothing keeps the no-match wording", async () => {
    // The control: nothing matched, so the tally is 0 on every account (one
    // shared resolve) and each says the wrong-library-path diagnosis it always
    // did.
    const nothingMatched = targetState(
      "empty",
      2,
      [
        { item_id: 11, reason: "not_found" },
        { item_id: 12, reason: "not_found" },
      ],
      tally(0),
    );
    renderShared({ admin: nothingMatched, "7": nothingMatched, "8": nothingMatched });

    expect(
      within(await accountStatus("George")).getByText(
        "No matching tracks; Plex copy left as is",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/none shared|nothing sent;/i)).toBeNull();
  });

  test("a long account name truncates inside a capped chip, whole in its reason", async () => {
    // Names fall back to an email. Badge is `whitespace-nowrap`, so an uncapped
    // chip widened the Title column past a 768px viewport (377px of chip in a
    // 242px column) and the row's actions scrolled off. jsdom has no layout,
    // so the cap and the one-line cut are pinned as the classes that make them.
    // The cut is a clamp that may break anywhere, not `truncate`: a `nowrap`
    // label makes the cap the Title column's minimum width.
    const name = "christopher.montgomery-wellington@example.com";
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { targets: ["7"], users: [{ ...GEORGE, name }] },
    );

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    const words = await hidden.findByText(`Not shared with ${name}`);
    expect(words).toHaveClass("line-clamp-1", "whitespace-normal", "break-all");
    const badge = badgeOf(words);
    expect(badge).toHaveClass("max-w-48");
    // The full words are kept where truncation can't reach them: the chip's
    // description, and the popover it opens.
    const sentence = `${name}'s Plex share hides this track's album. Change the album's labels or the share in Plex.`;
    expect(badge).toHaveAccessibleDescription(sentence);
    await userEvent.click(badge);
    expect(
      within(await screen.findByRole("dialog", { name: `Not shared with ${name}` })).getByText(
        sentence,
      ),
    ).toBeInTheDocument();
  });

  test("ticking an unrelated account re-renders no row", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { targets: ["7"], users: [GEORGE, JAMALE] },
    );
    await screen.findByText("Not shared with George");
    const jamale = screen.getByRole("checkbox", { name: "Jamale" });

    // Hold the debounced PATCH so the tick is the only change in play.
    vi.useFakeTimers();
    try {
      formatDurationSpy.mockClear();
      act(() => void fireEvent.click(jamale));
      expect(jamale).toBeChecked();
      // The chip map is rebuilt (the checked set changed), but the hidden
      // row's words are the same, so neither row may re-render.
      expect(formatDurationSpy).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  test("unticking an account drops its chips on the next render", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { targets: ["7"], users: [GEORGE, JAMALE] },
    );
    await screen.findByText("Not shared with George");

    vi.useFakeTimers();
    try {
      // Before any save or refetch: the optimistic tick alone decides it,
      // exactly as it hides George's status line.
      act(() => void fireEvent.click(screen.getByRole("checkbox", { name: "George" })));
      expect(screen.queryByText(/not shared/i)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  test("a track hidden from several accounts wears one chip that names them", async () => {
    renderShared({
      admin: OK,
      "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      "8": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
    });

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    const title =
      "The Plex shares for George and Jamale hide this track's album. Change the album's labels or the shares in Plex.";
    expect(
      badgeOf(await hidden.findByText("Not shared with 2 accounts")),
    ).toHaveAccessibleDescription(title);
    expect(hidden.queryByText(/not shared with george/i)).toBeNull();
  });

  test("an unchecked or failed account adds no chip", async () => {
    renderShared(
      {
        admin: OK,
        // Unticked since its last sync: its status line is gone, so its chip is.
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
        // A smart-playlist failure keeps its misses, but the copy is not what
        // this sync made; its status line carries the error instead.
        "8": targetState("failed", 1, [{ item_id: 12, reason: "not_shared" }], {
          error: "Plex won't change a smart playlist.",
        }),
      },
      { targets: ["8"] },
    );

    expect(
      within(await accountStatus("Jamale")).getByText("Plex won't change a smart playlist."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/not shared/i)).toBeNull();
  });

  test("while names load, the chip counts the account and never shows its id", async () => {
    server.use(
      http.get(USERS, async () => {
        await delay("infinite");
        return HttpResponse.json({ users: [] });
      }),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(11, "Visible"), track(12, "Hidden")]),
          target_plex_users: ["7"],
          plex: {
            admin: OK,
            "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    expect(badgeOf(hidden.getByText("Not shared with 1 account"))).toHaveAccessibleDescription(
      "An account's Plex share hides this track's album. Change the album's labels or the share in Plex.",
    );
    expect(hidden.queryByText(/\b7\b/)).toBeNull();
  });

  test("when names fail to load, or an account is gone, the chips count accounts", async () => {
    server.use(
      http.get(USERS, () => new HttpResponse(null, { status: 500 })),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(11, "Visible"), track(12, "Hidden")]),
          target_plex_users: ["7", "8"],
          plex: {
            admin: OK,
            "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
            "8": targetState("partial", 2, [
              { item_id: 11, reason: "not_shared" },
              { item_id: 12, reason: "not_shared" },
            ]),
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    expect(badgeOf(hidden.getByText("Not shared with 2 accounts"))).toHaveAccessibleDescription(
      "The Plex shares for 2 accounts hide this track's album. Change the album's labels or the shares in Plex.",
    );
    expect(
      within(screen.getByRole("row", { name: /Visible/ })).getByText(
        "Not shared with 1 account",
      ),
    ).toBeInTheDocument();
  });

  test("one named account and one the list no longer has are counted, not half-named", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
        "9": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { targets: ["7", "9"], users: [GEORGE] },
    );

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    expect(
      badgeOf(await hidden.findByText("Not shared with 2 accounts")),
    ).toHaveAccessibleDescription(
      "The Plex shares for 2 accounts hide this track's album. Change the album's labels or the shares in Plex.",
    );
    expect(hidden.queryByText(/\b9\b/)).toBeNull();
  });

  test("a failed admin push doesn't turn one account's hidden tracks into a global badge", async () => {
    renderShared({
      // The owner's push failed and zeroed its tally, so the shared badge is
      // read off George's state: the first with a tally. His hidden track is
      // his fact alone and must not become "Not in Plex" for everyone.
      admin: targetState("failed", 0, [], {
        matched_by: { path: 0, artist_title: 0, album_length: 0 },
        error: "Couldn’t sync to this Plex account.",
      }),
      "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      "8": OK,
    });

    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    expect(await hidden.findByText("Not shared with George")).toBeInTheDocument();
    expect(screen.queryByText(/not in plex/i)).toBeNull();
    expect(screen.queryByText(/in plex once/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /^Match / })).toBeNull();
  });

  test("with the owner unticked, the row badges come from an account that saw everything", async () => {
    // A track listed twice whose album George's share hides: his list holds it
    // as two `not_shared` rows, Jamale's (no filter) as one collapsed repeat.
    // George's id sorts first, and both carry a tally, so reading the first
    // account would lose the badge.
    const twice = [track(11, "Visible"), track(13, "Twice"), { ...track(13, "Twice"), uid: "u13b" }];
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER, GEORGE, JAMALE] })),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail(twice),
          sync_to_owner: false,
          target_plex_users: ["7", "8"],
          plex: {
            "7": targetState("partial", 2, [
              { item_id: 13, reason: "not_shared" },
              { item_id: 13, reason: "not_shared" },
            ]),
            "8": targetState("partial", 1, [{ item_id: 13, reason: "duplicate_collapsed" }]),
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    expect(await screen.findAllByText("In Plex once")).toHaveLength(2);
    expect(await screen.findAllByText("Not shared with George")).toHaveLength(2);
    expect(screen.queryByText("Not in Plex")).toBeNull();
  });

  test("with only a restricted account, its hidden tracks still never become badges", async () => {
    renderShared(
      { "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      { targets: ["7"] },
    );
    const hidden = within(await screen.findByRole("row", { name: /Hidden/ }));
    expect(await hidden.findByText("Not shared with George")).toBeInTheDocument();
    expect(screen.queryByText(/not in plex|in plex once/i)).toBeNull();
    // A miss badge would also offer Match on the row; a share is not fixed there.
    expect(screen.queryByRole("button", { name: /^Match / })).toBeNull();
  });

  /** Render a playlist listing track 13 twice, with these records. */
  function renderTwice(
    plex: Record<string, unknown>,
    record: { target_plex_users: string[]; sync_to_owner: boolean },
  ) {
    const twice = [track(11, "Visible"), track(13, "Twice"), { ...track(13, "Twice"), uid: "u13b" }];
    server.use(
      http.get(USERS, () => HttpResponse.json({ users: [OWNER, GEORGE, JAMALE] })),
      http.get(BASE, () => HttpResponse.json({ ...detail(twice), ...record, plex })),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
  }

  test("an unticked owner's leftover entry never outranks a ticked account as badge source", async () => {
    // The owner's removal did not confirm, so the server kept its entry: a
    // tally and an EMPTY miss list. Read first, it would wipe every badge.
    renderTwice(
      {
        admin: targetState("ok", 0, []),
        "8": targetState("partial", 1, [{ item_id: 13, reason: "duplicate_collapsed" }]),
      },
      { target_plex_users: ["8"], sync_to_owner: false },
    );
    expect(await screen.findAllByText("In Plex once")).toHaveLength(2);
  });

  test("an unticked shared account's leftover entry never outranks a ticked one", async () => {
    // George is unticked, his removal unconfirmed: a complete `ok` entry with
    // nothing missing would outrank Jamale's (which holds a hidden row) on
    // completeness alone, and wipe Jamale's "Not in Plex" badges.
    renderTwice(
      {
        "7": targetState("ok", 0, []),
        "8": targetState("partial", 2, [
          { item_id: 11, reason: "not_shared" },
          { item_id: 13, reason: "not_found" },
        ]),
      },
      { target_plex_users: ["8"], sync_to_owner: false },
    );
    expect(await screen.findAllByText("Not in Plex")).toHaveLength(2);
  });

  test("a capped restricted list never outranks a complete one as badge source", async () => {
    // George's list is cut (1 of 3 carried) and shows no `not_shared` row, so
    // nothing says his share hid nothing; Jamale's is complete.
    renderTwice(
      {
        "7": targetState("partial", 3, [{ item_id: 1000, reason: "not_found" }]),
        "8": targetState("partial", 2, [
          { item_id: 1000, reason: "not_found" },
          { item_id: 13, reason: "duplicate_collapsed" },
        ]),
      },
      { target_plex_users: ["7", "8"], sync_to_owner: false },
    );
    expect(await screen.findAllByText("In Plex once")).toHaveLength(2);
  });

  test("a share filter that arrives on a later account-list load reaches the popover", async () => {
    let calls = 0;
    server.use(
      http.get(USERS, () => {
        calls += 1;
        const george = calls === 1 ? GEORGE : { ...GEORGE, labels: ["George"] };
        return HttpResponse.json({ users: [george] });
      }),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(11, "Visible"), track(12, "Hidden")]),
          target_plex_users: ["7"],
          plex: {
            admin: OK,
            "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Not shared with George");

    // A window refocus refetches the account list; the chip's words are the
    // same, only its popover's content changed.
    try {
      act(() => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      });
      await waitFor(() => expect(calls).toBe(2));
    } finally {
      focusManager.setFocused(undefined);
    }
    await userEvent.click(badgeOf(await screen.findByText("Not shared with George")));
    const dialog = within(await screen.findByRole("dialog", { name: "Not shared with George" }));
    expect(await dialog.findByRole("listitem")).toHaveTextContent(
      "George — allows only label “George”",
    );
  });

  test("with one account unnamed, the popover counts instead of listing half", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
        "9": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { targets: ["7", "9"], users: [{ ...GEORGE, labels: ["George"] }] },
    );
    await userEvent.click(badgeOf(await screen.findByText("Not shared with 2 accounts")));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.queryByRole("listitem")).toBeNull();
    expect(
      dialog.getByText(
        "The Plex shares for 2 accounts hide this track's album. Change the album's labels or the shares in Plex.",
      ),
    ).toBeVisible();
  });

  test("a label listed twice is counted once", async () => {
    renderShared(
      { admin: OK, "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      { targets: ["7"], users: [{ ...GEORGE, labels: ["A", "A"], excluded_labels: ["B", "B"] }] },
    );
    await userEvent.click(badgeOf(await screen.findByText("Not shared with George")));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByRole("listitem")).toHaveTextContent(
      "George — allows only label “A”; excludes label “B”",
    );
  });

  test("beside a filtered share, an account with no known filter still says why", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
        "8": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      { users: [{ ...GEORGE, labels: ["George"] }, JAMALE] },
    );
    await userEvent.click(badgeOf(await screen.findByText("Not shared with 2 accounts")));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "George — allows only label “George”",
      "Jamale — share hides it",
    ]);
  });

  test("the chip is a 24px target with one focus ring and a hover wash", async () => {
    // jsdom has no layout or hover, so the classes that do it are pinned.
    renderShared(
      { admin: OK, "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      { targets: ["7"] },
    );
    const chip = badgeOf(await screen.findByText("Not shared with George"));
    expect(chip).toHaveClass("min-h-6", "outline-none", "hover:bg-warning/10");
  });

  // ---- The "Not shared" chip opens a popover: names by tap and keyboard ----

  test("tapping the chip names each account and what its share allows or excludes", async () => {
    renderShared(
      {
        admin: OK,
        "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
        "8": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]),
      },
      {
        users: [
          { ...GEORGE, labels: ["George"] },
          { ...JAMALE, excluded_labels: ["Rock", "Pop"] },
        ],
      },
    );
    const chip = badgeOf(await screen.findByText("Not shared with 2 accounts"));
    expect(screen.queryByRole("dialog")).toBeNull();

    await userEvent.click(chip);
    const dialog = within(await screen.findByRole("dialog", { name: "Not shared with 2 accounts" }));
    const lines = dialog.getAllByRole("listitem").map((item) => item.textContent);
    expect(lines).toEqual([
      "George — allows only label “George”",
      "Jamale — excludes labels “Rock” and “Pop”",
    ]);
    expect(dialog.getByText("Change the album's labels or the shares in Plex.")).toBeVisible();
  });

  test("one share that both allows and excludes labels names both", async () => {
    renderShared(
      { admin: OK, "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      {
        targets: ["7"],
        users: [{ ...GEORGE, labels: ["Kids", "Xmas", "Pop"], excluded_labels: ["Live"] }],
      },
    );
    await userEvent.click(badgeOf(await screen.findByText("Not shared with George")));
    const dialog = within(await screen.findByRole("dialog", { name: "Not shared with George" }));
    expect(dialog.getByRole("listitem")).toHaveTextContent(
      "George — allows only labels “Kids”, “Xmas” or “Pop”; excludes label “Live”",
    );
    expect(dialog.getByText("Change the album's labels or the share in Plex.")).toBeVisible();
  });

  test("the chip opens from the keyboard and Escape returns focus to it", async () => {
    renderShared(
      { admin: OK, "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      { targets: ["7"], users: [{ ...GEORGE, labels: ["George"] }] },
    );
    const chip = badgeOf(await screen.findByText("Not shared with George"));
    act(() => chip.focus());
    expect(chip).toHaveFocus();

    await userEvent.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog", { name: "Not shared with George" });
    expect(within(dialog).getByRole("listitem")).toHaveTextContent(
      "George — allows only label “George”",
    );
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(chip).toHaveFocus();
  });

  test("names and labels from Plex render as isolated text, never as markup", async () => {
    const name = '<img src="x" onerror="alert(1)">';
    // U+202E (right-to-left override) would mirror the words after it unless
    // the label is isolated.
    const label = "\u202Eevil";
    renderShared(
      { admin: OK, "7": targetState("partial", 1, [{ item_id: 12, reason: "not_shared" }]) },
      { targets: ["7"], users: [{ ...GEORGE, name, labels: [label] }] },
    );
    await userEvent.click(badgeOf(await screen.findByText(`Not shared with ${name}`)));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.querySelector("img")).toBeNull();
    const isolated = [...dialog.querySelectorAll("bdi")].map((bdi) => bdi.textContent);
    expect(isolated).toEqual([name, label]);
  });

  test("says no matching tracks when nothing resolved and no copy exists", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: {
            admin: {
              rating_key: null,
              status: "empty",
              missing: 3,
              missing_tracks: [],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // The worse of the two empty outcomes — the user pressed Sync and Plex got
    // nothing — so it must not read quieter than "copy left as is": same
    // warning tone, and the label says what actually happened.
    const line = await screen.findByText(
      "No matching tracks; nothing sent to Plex",
    );
    expect(line).toHaveClass("text-warning");
  });

  test("an empty playlist that synced nothing is not an alarm", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([]),
          plex: {
            admin: {
              rating_key: null,
              status: "empty",
              missing: 0,
              missing_tracks: [],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // No tracks resolved because there were none to resolve — nothing went
    // wrong, so no warning tone; "nothing sent to Plex" is for a real miss.
    const line = await screen.findByText("Nothing to sync");
    expect(line).not.toHaveClass("text-warning");
    expect(
      screen.queryByText("No matching tracks; nothing sent to Plex"),
    ).toBeNull();
  });

  test("an emptied playlist with an earlier Plex copy says the copy was left, not that nothing matched", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([]),
          plex: {
            admin: {
              rating_key: "500",
              status: "empty",
              missing: 0,
              missing_tracks: [],
              matched_by: { path: 0, artist_title: 0, album_length: 0 },
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    // Every track was removed, so there was nothing to match: "No matching
    // tracks" is the wrong-library-path diagnosis and would send the user to
    // Settings. The old copy on Plex no longer matches the playlist, so the
    // line still warns.
    const line = await screen.findByText("Nothing to sync; Plex copy left as is");
    expect(line).toHaveClass("text-warning");
    expect(screen.queryByText(/no matching tracks/i)).toBeNull();
  });

  // ——— How the tracks matched (PlexMatchCounts). The bug this exists for: a
  // wrong library_path made every path lookup miss for the app's whole life
  // while the weakest fallback carried 100% of every sync, and every sync still
  // reported a flat "ok". These pin that a sync now says HOW it matched — and,
  // just as hard, that a record with no tally stays silent instead of reading
  // as "0 by file". ———

  /** The exact caveat the mixed case shows; asserted verbatim so a reworded
   * warning can't quietly stop saying what a weak match risks. */
  const WEAK_NOTE =
    "The rest were matched on their tags rather than their files, which can land on a different copy of a track.";

  /** An admin target that pushed cleanly, carrying a per-rung tally. Unnamed
   * rungs default to 0 exactly as the server's model does. */
  function adminMatched(counts: {
    path?: number;
    artist_title?: number;
    album_length?: number;
  }) {
    return {
      admin: {
        rating_key: "900",
        status: "ok",
        missing: 0,
        missing_tracks: [],
        matched_by: { path: 0, artist_title: 0, album_length: 0, ...counts },
        synced_at: "2026-08-16T10:00:00+00:00",
        error: null,
      },
    };
  }

  /** Render the detail page against one `plex` state map. */
  function renderWithPlex(plex: Record<string, unknown>) {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({ ...detail([track(1, "Alpha")]), plex }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
  }

  /** The match summary in every shape it has, asserted absent wholesale — for
   * the records that must stay SILENT (a failed push's zeros, a pre-tally
   * record) rather than read as "nothing matched", which is a wrong library
   * path.
   *
   * The first pin is the load-bearing one: `MatchSummary` opens with the tally
   * sentence unconditionally, so if the block renders at all this line is on
   * the page. It pins the words that OPEN that sentence, which no wording of it
   * can drop — an earlier `/^Last sync matched \d/` stopped matching the moment
   * the all-zero case started saying "no tracks" instead of a digit, and both
   * of these tests went on passing with the alarm fully rendered.
   *
   * The rest name the alarm's own wordings, one per line of copy that exists,
   * so a failure says WHICH one leaked rather than only that something did. */
  function expectNoMatchSummary() {
    expect(screen.queryByText(/^Last sync matched/)).not.toBeInTheDocument();
    // "Nothing matched at all — not by file, and not by tags." (every rung
    // missed)…
    expect(
      screen.queryByText(/nothing matched at all/i),
    ).not.toBeInTheDocument();
    // …"Nothing matched by file." (the tags found tracks, the files didn't)…
    expect(
      screen.queryByText(/nothing matched by file/i),
    ).not.toBeInTheDocument();
    // …and the clause the mixed tally sentence spells out.
    expect(screen.queryByText(/none by file/i)).not.toBeInTheDocument();
  }

  test("a sync that found every track by file says so, and says nothing else", async () => {
    renderWithPlex(adminMatched({ path: 28 }));
    expect(
      await screen.findByText("Last sync matched 28 tracks by file."),
    ).toBeInTheDocument();
    // The overwhelmingly common outcome: one muted line and no escalation —
    // neither the weak-match caveat nor the broken-path warning.
    expect(
      screen.getByText("Last sync matched 28 tracks by file."),
    ).toHaveClass("text-muted-foreground");
    expect(screen.queryByText(WEAK_NOTE)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/nothing matched by file/i),
    ).not.toBeInTheDocument();
  });

  test("a partly-weak sync counts each method and stays out of the warning box", async () => {
    renderWithPlex(
      adminMatched({ path: 22, artist_title: 4, album_length: 2 }),
    );
    expect(
      await screen.findByText(
        "Last sync matched 28 tracks: 22 by file; 4 by artist and title; 2 by album, title and length.",
      ),
    ).toBeInTheDocument();
    // Some tracks DID match by file, so the path config is working: the caveat
    // is muted body text, not the warning box. Escalating an ordinary handful
    // of tag matches would teach the user to ignore the box that matters.
    expect(screen.getByText(WEAK_NOTE)).toHaveClass("text-muted-foreground");
    expect(
      screen.queryByText(/nothing matched by file/i),
    ).not.toBeInTheDocument();
  });

  test("a sync where nothing matched by file warns, and names the setting to fix", async () => {
    renderWithPlex(adminMatched({ artist_title: 22, album_length: 6 }));
    // The zero is SPELLED OUT. Dropping the clause because it is zero would
    // hide the one fact the owner needed for years.
    expect(
      await screen.findByText(
        "Last sync matched 28 tracks: none by file; 22 by artist and title; 6 by album, title and length.",
      ),
    ).toBeInTheDocument();
    const warning = screen.getByText(/Nothing matched by file\./).closest("p");
    expect(warning).toHaveClass("bg-warning/10");
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
    // …and names the action that REFRESHES the evidence: the sentence above
    // describes the last sync, so it stays stale until the user syncs again.
    expect(warning).toHaveTextContent(/then sync again to re-test/);
  });

  test("a one-track sync counts it in the singular", async () => {
    renderWithPlex(adminMatched({ path: 1 }));
    // The singular branch of the counts sentence — a tally of one reads
    // "1 track", never "1 tracks".
    expect(
      await screen.findByText("Last sync matched 1 track by file."),
    ).toBeInTheDocument();
  });

  test("a failed target's all-zero tally is silence, not a 'none by file' alarm", async () => {
    renderWithPlex({
      admin: {
        rating_key: "900",
        status: "failed",
        missing: 0,
        missing_tracks: [],
        // The server zeroes the tally on a per-target failure even when the
        // library resolution itself succeeded — so zero here is "no news",
        // and reading it as evidence would invent the false alarm this whole
        // surface exists to avoid.
        matched_by: { path: 0, artist_title: 0, album_length: 0 },
        synced_at: "2026-08-16T10:00:00+00:00",
        error: "Couldn’t sync to this Plex account.",
      },
    });
    expect(
      await screen.findByText("Couldn’t sync to this Plex account."),
    ).toBeInTheDocument();
    // Not one word about matching, in any wording: the alarm here would sit
    // beside "Couldn’t sync to this Plex account." and blame the library path
    // for a push that never got as far as looking.
    expectNoMatchSummary();
  });

  test("an 'empty' sync's REAL all-zero tally is the loudest diagnosis, not silence", async () => {
    renderWithPlex({
      admin: {
        rating_key: "900",
        status: "empty",
        missing: 1,
        missing_tracks: [
          {
            item_id: 1,
            title: "Alpha",
            albumartist: "A",
            album: "B",
            reason: "not_found",
          },
        ],
        // Zeros the RESOLVE produced: every rung missed. That is a different
        // fact from a failed push's zeros (no news) and from a pre-tally record
        // (no field at all), and both of those keep their silence above.
        matched_by: { path: 0, artist_title: 0, album_length: 0 },
        synced_at: "2026-08-16T10:00:00+00:00",
        error: null,
      },
    });
    // Never "matched 0 tracks by file": no rung found anything, so naming the
    // file rung would report the strongest evidence as merely the one that lost.
    expect(
      await screen.findByText("Last sync matched no tracks."),
    ).toBeInTheDocument();
    const warning = screen.getByText(/Nothing matched at all/).closest("p");
    expect(warning).toHaveTextContent(/not by file, and not by tags/);
    // The pointer at the likely cause is the entire reason to surface this.
    expect(warning?.querySelector("a")).toHaveAttribute(
      "href",
      "/settings/integrations",
    );
    // NOT the partial-case wording: it describes a tag fallback that, here,
    // rescued nothing.
    expect(
      screen.queryByText(/fell back to matching/i),
    ).not.toBeInTheDocument();
  });

  test("a sync that matched nothing at all announces the path pointer", async () => {
    let synced = false;
    const after = {
      admin: {
        rating_key: "900",
        status: "empty",
        missing: 1,
        missing_tracks: [],
        matched_by: { path: 0, artist_title: 0, album_length: 0 },
        synced_at: "2026-08-16T10:00:00+00:00",
        error: null,
      },
    };
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    const region = document.querySelector('p[aria-live="polite"]');
    expect(region?.textContent).toBe("");
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    // `hasWeakMatches` is `path < total`, false when everything is zero — so
    // this outcome used to be announced as nothing at all.
    await waitFor(() =>
      expect(region).toHaveTextContent(
        "Last sync matched no tracks — check the Plex library path in Settings.",
      ),
    );
  });

  test("a playlist synced before the tally existed says nothing about matching", async () => {
    renderWithPlex({
      // No `matched_by` at all: the field is optional on the wire, and every
      // record written before the server started tallying looks like this.
      admin: {
        rating_key: "900",
        status: "ok",
        missing: 0,
        missing_tracks: [],
        synced_at: "2026-08-16T10:00:00+00:00",
        error: null,
      },
    });
    expect(await screen.findByText("Synced")).toBeInTheDocument();
    expect(screen.queryByText(/by file/i)).not.toBeInTheDocument();
  });

  test("the tally is reported once for the sync, not once per Plex account", async () => {
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          // One library lookup serves every account, so both targets carry the
          // SAME numbers. Printing them under each name would say each account
          // was looked up separately.
          plex: {
            ...adminMatched({ path: 28 }),
            "7": { ...adminMatched({ path: 28 }).admin, rating_key: "901" },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    expect(
      await screen.findByRole("checkbox", { name: /partner/i }),
    ).toBeChecked();
    expect(
      screen.getAllByText("Last sync matched 28 tracks by file."),
    ).toHaveLength(1);
  });

  test("a failed admin push doesn't erase the tally a target that went through recorded", async () => {
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          plex: {
            // The owner's own push failed, so the server zeroed ITS tally. The
            // library scan runs ONCE, before the per-target loop
            // (`sync_playlist_to_targets`), so the target that did go through
            // carries the numbers that scan produced — the same ones admin
            // would have carried.
            admin: {
              rating_key: "900",
              status: "failed",
              missing: 0,
              missing_tracks: [],
              matched_by: { path: 0, artist_title: 0, album_length: 0 },
              synced_at: "2026-08-16T10:00:00+00:00",
              error: "Couldn’t sync to this Plex account.",
            },
            "7": {
              ...adminMatched({ artist_title: 28 }).admin,
              rating_key: "901",
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    // Reading `admin` alone renders NOTHING here: the summary, and with it the
    // "nothing matched by file" warning this surface exists for, disappears on
    // a sync whose library scan did run and matched every track by tags alone —
    // the exact signature of a wrong library path.
    expect(
      await screen.findByText(
        "Last sync matched 28 tracks: none by file; 28 by artist and title.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Nothing matched by file\./).closest("p"),
    ).toHaveClass("bg-warning/10");
    // …and it says so WITHOUT covering for the push that failed.
    expect(
      screen.getByText("Couldn’t sync to this Plex account."),
    ).toBeInTheDocument();
  });

  test("a failed admin push doesn't erase the row badges a target that went through recorded", async () => {
    // The same bug shape as the tally above, one surface over: plexMissesByItem
    // read `plex.admin.missing_tracks`, and a failed push stores that as [] —
    // so every per-row "Not in Plex" badge vanished exactly when a target that
    // DID go through had recorded the misses. One library scan serves every
    // target, so the succeeding target's list is the same one admin would have
    // carried.
    server.use(
      http.get(USERS, () =>
        HttpResponse.json({
          users: [PARTNER],
        }),
      ),
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          target_plex_users: ["7"],
          plex: {
            admin: {
              rating_key: "900",
              status: "failed",
              missing: 0,
              missing_tracks: [],
              matched_by: { path: 0, artist_title: 0, album_length: 0 },
              synced_at: "2026-08-16T10:00:00+00:00",
              error: "Couldn’t sync to this Plex account.",
            },
            "7": {
              ...adminMatched({ path: 27 }).admin,
              rating_key: "901",
              missing: 1,
              missing_tracks: [{ item_id: 1, reason: "not_found" }],
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });

    expect(await screen.findByText("Not in Plex")).toBeInTheDocument();
  });

  test("a sync where every target failed still says nothing about matching", async () => {
    const failed = (ratingKey: string) => ({
      rating_key: ratingKey,
      status: "failed",
      missing: 0,
      missing_tracks: [],
      matched_by: { path: 0, artist_title: 0, album_length: 0 },
      synced_at: "2026-08-16T10:00:00+00:00",
      error: "Couldn’t sync to this Plex account.",
    });
    renderWithPlex({ admin: failed("900"), "7": failed("901") });

    expect(await screen.findByText("Alpha")).toBeInTheDocument();
    // Looking past admin for numbers must not turn "no target has any" into "0
    // by file": to a user whose sync never got far enough to look, that reads
    // as a broken library path.
    expectNoMatchSummary();
  });

  test("a sync that matched nothing by file announces it in the live region", async () => {
    let synced = false;
    const after = adminMatched({ artist_title: 3 });
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    // The region is MOUNTED and empty before the sync — a live region inserted
    // together with its text is not announced. The assertions below then watch
    // that same element gain the sentence.
    const region = document.querySelector('p[aria-live="polite"]');
    expect(region).not.toBeNull();
    expect(region?.textContent).toBe("");
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    await waitFor(() =>
      expect(region).toHaveTextContent(
        "Plex sync: Synced. Last sync matched 3 tracks: none by file; 3 by artist and title. " +
          "Nothing matched by file — check the Plex library path in Settings.",
      ),
    );
  });

  test("announces the tally after a failed admin push, as one readable sentence", async () => {
    let synced = false;
    const after = {
      admin: {
        rating_key: "900",
        status: "failed",
        missing: 0,
        missing_tracks: [],
        matched_by: { path: 0, artist_title: 0, album_length: 0 },
        synced_at: "2026-08-16T10:00:00+00:00",
        error: "Couldn’t sync to this Plex account.",
      },
      "7": { ...adminMatched({ artist_title: 3 }).admin, rating_key: "901" },
    };
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    const region = document.querySelector('p[aria-live="polite"]');
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );

    // Read aloud in one go, so the seam between the status and the tally has to
    // be one full stop: a server error label already ends in one, where
    // "Synced" does not, and only a failed target with the numbers surviving
    // elsewhere puts the two together.
    await waitFor(() =>
      expect(words(region?.textContent ?? "")).toBe(
        "Plex sync: Couldn’t sync to this Plex account. " +
          "Last sync matched 3 tracks: none by file; 3 by artist and title. " +
          "Nothing matched by file — check the Plex library path in Settings.",
      ),
    );
  });

  test("a sync that leaned on weaker matches announces the counts AND the caveat", async () => {
    let synced = false;
    const after = adminMatched({ path: 22, artist_title: 6 });
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    const region = document.querySelector('p[aria-live="polite"]');
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    // The middle branch: BOTH the counts sentence and the weak-match caveat —
    // a matchAnnouncement that returns "" on a mixed tally leaves this silent
    // and the test fails.
    await waitFor(() =>
      expect(words(region?.textContent ?? "")).toBe(
        "Plex sync: Synced. Last sync matched 28 tracks: 22 by file; 6 by artist and title. " +
          WEAK_NOTE,
      ),
    );
  });

  test("a healthy sync announces exactly what it always did", async () => {
    let synced = false;
    const after = adminMatched({ path: 3 });
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    const region = document.querySelector('p[aria-live="polite"]');
    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    // Exact equality of the WORDS is the point: everything-by-file is the
    // normal case, so the announcement gains not one word (the invisible
    // re-announcement token is stripped by `words`). The counts are still on
    // screen for anyone who goes looking.
    await waitFor(() =>
      expect(words(region?.textContent ?? "")).toBe("Plex sync: Synced"),
    );
    expect(
      await screen.findByText("Last sync matched 3 tracks by file."),
    ).toBeInTheDocument();
  });

  test("a repeat sync outcome still re-announces, even when the words are identical", async () => {
    // Every sync returns the SAME outcome: the exact case where a plain
    // setStatusMsg(sameString) bails in React (identical text, no DOM
    // mutation) and assistive tech hears nothing — the "still broken" step of
    // the repair loop this region exists for (sync, hear the result, fix the
    // cause, sync again). The region must announce it anyway: its rendered
    // content has to differ between the two syncs (the page does that with an
    // invisible re-announcement token; a revert to plain state loses it).
    let synced = false;
    const after = adminMatched({ artist_title: 3 });
    const sentence =
      "Plex sync: Synced. Last sync matched 3 tracks: none by file; 3 by artist and title. " +
      "Nothing matched by file — check the Plex library path in Settings.";
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: synced ? after : {},
        }),
      ),
      http.post(`${BASE}/sync`, () => {
        synced = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: after,
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    const region = document.querySelector('p[aria-live="polite"]');
    expect(region?.textContent).toBe("");

    await userEvent.click(
      screen.getByRole("button", { name: /sync to plex/i }),
    );
    await waitFor(() =>
      expect(words(region?.textContent ?? "")).toBe(sentence),
    );
    const first = region?.textContent;
    expect(first).not.toBe(sentence); // the token is present; the words are exact

    // Second sync, byte-identical outcome. (findByRole also re-gates on the
    // button having come back from "Syncing…", i.e. the first mutation
    // settled.)
    await userEvent.click(
      await screen.findByRole("button", { name: /sync to plex/i }),
    );
    // Same words the user should hear again, but the region's rendered content
    // CHANGED between the two identical announcements.
    await waitFor(() => expect(region?.textContent).not.toBe(first));
    expect(words(region?.textContent ?? "")).toBe(sentence);
  });

  test("delete dialog notes Plex removal when the playlist has Plex copies", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: {
            admin: {
              rating_key: "1",
              status: "ok",
              missing: 0,
              synced_at: "2026-06-07T01:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /delete playlist/i }),
    );
    expect(
      await screen.findByText(/also removes it from Plex/i),
    ).toBeInTheDocument();
  });

  test("delete dialog omits the Plex note when there are no Plex copies", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({ ...detail([track(1, "Alpha")]), plex: {} }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /delete playlist/i }),
    );
    expect(
      screen.queryByText(/also removes it from Plex/i),
    ).not.toBeInTheDocument();
  });

  test("delete dialog counts the synced Plex copies that actually exist", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          plex: {
            admin: {
              rating_key: "1",
              status: "ok",
              missing: 0,
              synced_at: "2026-06-07T01:00:00+00:00",
              error: null,
            },
            "7": {
              rating_key: "2",
              status: "ok",
              missing: 0,
              missing_tracks: [],
              synced_at: "2026-06-07T01:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /delete playlist/i }),
    );
    expect(
      await screen.findByText(
        /Also removes its 2 synced Plex copies on Plex\./,
      ),
    ).toBeInTheDocument();
  });

  test("delete dialog omits the synced-copies note when no copy has a rating key", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          // A target that was never created on Plex (no rating_key) must not be
          // counted as a synced copy — even though it occupies a plex slot.
          plex: {
            admin: {
              rating_key: null,
              status: "failed",
              missing: 0,
              synced_at: null,
              error: "boom",
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /delete playlist/i }),
    );
    expect(screen.queryByText(/synced Plex/)).not.toBeInTheDocument();
  });

  // ——— Focus restoration (characterization: pins the pendingFocus engine the
  // useFocusAfterMutation swap must preserve exactly) ———

  test("removing a middle track focuses the surviving row's Remove button", async () => {
    let removed = false;
    const before = [track(1, "Alpha"), track(2, "Beta"), track(3, "Gamma")];
    const after = [track(1, "Alpha"), track(3, "Gamma")];
    server.use(
      http.get(BASE, () => HttpResponse.json(detail(removed ? after : before))),
      http.delete(`${BASE}/entries/u2`, () => {
        removed = true;
        return HttpResponse.json(detail(after));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Beta");
    await userEvent.click(screen.getByRole("button", { name: /remove beta/i }));
    // Gamma slides up into Beta's slot — its Remove button takes focus.
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /remove gamma/i }),
      ).toHaveFocus(),
    );
  });

  test("removing the last remaining track moves focus to the empty state", async () => {
    let removed = false;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail(removed ? [] : [track(1, "Alpha")])),
      ),
      http.delete(`${BASE}/entries/u1`, () => {
        removed = true;
        return HttpResponse.json(detail([]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /remove alpha/i }),
    );
    // Deliberately element-shape-agnostic (today a <p>, post-migration an
    // EmptyState wrapper): whatever holds focus must carry the empty copy.
    await waitFor(() => {
      const active = document.activeElement as HTMLElement | null;
      expect(active?.textContent ?? "").toContain("No tracks yet");
    });
  });

  test("each row's controls keep their reading order, and the stacked layout names a real container", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([pendingTrack("p1", "Ghosted"), track(2, "Beta")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Beta");
    // On a phone the actions move to their own line by CSS alone; the DOM, and
    // so the tab order and what a screen reader reads, must not move with them.
    const rows = screen.getAllByRole("row").slice(1); // drop the header row
    expect(
      rows.map((row) =>
        within(row)
          .getAllByRole("button")
          .map((button) => button.getAttribute("aria-label")),
      ),
    ).toEqual([
      ["Match Ghosted", "Move Ghosted up", "Move Ghosted down", "Remove Ghosted"],
      ["Move Beta up", "Move Beta down", "Remove Beta"],
    ]);
    // ...and the actions cell stays the LAST cell of its row: moving it in the
    // DOM would move the tab order and the reading order with it.
    expect(
      rows.map((row) =>
        within(row)
          .getAllByRole("cell")
          .map((cell) => within(cell).queryAllByRole("button").length),
      ),
    ).toEqual([
      [0, 0, 0, 4],
      [0, 0, 0, 3],
    ]);
    // The half of the fix that works at every width: a truncated title or meta
    // line keeps the Title column as wide as the whole text (an auto-layout
    // table column cannot be narrowed by `truncate`), so the actions scroll off.
    for (const row of rows) {
      expect(within(row).getAllByRole("cell")[1].querySelector(".truncate")).toBeNull();
    }
    // Wiring only, not layout (jsdom lays nothing out): the stacked variants
    // exist, each names a container an ancestor declares, and every one is the
    // owner's single threshold read as a MAX, so the wide table is untouched.
    // A renamed container would apply none of them, silently, and the list
    // would scroll sideways on a phone again; a `@min-` would stack desktops.
    const scope = screen.getByRole("table").parentElement as HTMLElement;
    expect(containerQueryVariants(scope)).not.toEqual([]);
    expect(unwiredContainerQueries(scope)).toEqual([]);
    expect(
      containerQueryVariants(scope).filter((cls) => !cls.startsWith("@max-[28rem]/tracks:")),
    ).toEqual([]);
  });

  test("moving a track to the end keeps focus on its enabled reorder button", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.put(`${BASE}/tracks`, () =>
        HttpResponse.json(detail([track(2, "Beta"), track(1, "Alpha")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /move alpha down/i }),
    );
    // Alpha is now last: its "down" button is disabled, so focus falls to the
    // sibling "up" button — never stranded on <body>.
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /move alpha up/i }),
      ).toHaveFocus(),
    );
  });

  // ——— Phase 3 redesign contract ———

  test("renders the playlist name as the page h1 (focusable for RouteAnnouncer)", async () => {
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    const h1 = await screen.findByRole("heading", {
      level: 1,
      name: "Late night",
    });
    expect(h1).toHaveAttribute("tabindex", "-1");
  });

  test("a successful reorder also fires a visible toast", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(detail([track(1, "Alpha"), track(2, "Beta")])),
      ),
      http.put(`${BASE}/tracks`, () =>
        HttpResponse.json(detail([track(2, "Beta"), track(1, "Alpha")])),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /move alpha down/i }),
    );
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith("Moved Alpha to position 2"),
    );
  });

  test("a successful removal also fires a visible toast", async () => {
    let removed = false;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail(
            removed
              ? [track(2, "Beta")]
              : [track(1, "Alpha"), track(2, "Beta")],
          ),
        ),
      ),
      http.delete(`${BASE}/entries/u1`, () => {
        removed = true;
        return HttpResponse.json(detail([track(2, "Beta")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /remove alpha/i }),
    );
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith("Removed Alpha"),
    );
  });

  // ——— Artwork editor (Task 6) ———

  test("uploads custom artwork and the header cover shows the new hash", async () => {
    let uploaded = false;
    let bodyLen = -1;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: uploaded ? "newhash" : null,
        }),
      ),
      http.put(`${BASE}/artwork`, async ({ request }) => {
        bodyLen = (await request.arrayBuffer()).byteLength;
        uploaded = true;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: "newhash",
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    // No custom artwork yet (no cover-art image in the header).
    expect(document.querySelector('[data-slot="cover-art"]')).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /edit artwork/i }),
    );
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFile()] },
    });
    // The raw image bytes reach the endpoint, all 8 of makeImageFile's…
    await waitFor(() => expect(bodyLen).toBe(8));
    // …and the detail refetch re-renders the header cover with the content-hash
    // cache-bust (Task 5's `?v=<hash>`).
    await waitFor(() => {
      const img = document.querySelector('[data-slot="cover-art"]');
      expect(img?.getAttribute("src") ?? "").toContain("newhash");
    });
  });

  test("removes custom artwork and the header falls back to the collage", async () => {
    let removed = false;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: removed ? null : "abc",
          cover_album_ids: [11, 22],
        }),
      ),
      http.delete(`${BASE}/artwork`, () => {
        removed = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    // Custom artwork shows first (a single cover image, not the collage).
    expect(document.querySelector('[data-slot="cover-art"]')).not.toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /edit artwork/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /remove artwork/i }),
    );
    // With the custom art gone the album-cover collage takes over.
    await waitFor(() =>
      expect(
        document.querySelector('[data-slot="playlist-cover-collage"]'),
      ).not.toBeNull(),
    );
  });

  test("the Remove button is hidden when there is no custom artwork", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: null,
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /edit artwork/i }),
    );
    expect(
      screen.queryByRole("button", { name: /remove artwork/i }),
    ).not.toBeInTheDocument();
  });

  test("refuses an over-8-MB pick without uploading, then recovers on a smaller one", async () => {
    // The invariant: an oversize file is refused BEFORE the network, so this
    // counter must still read 0 when the message is on screen. Asserting only
    // the message would pass a version that uploaded the file anyway.
    let puts = 0;
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.put(`${BASE}/artwork`, () => {
        puts += 1;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: "newhash",
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(screen.getByRole("button", { name: /edit artwork/i }));
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFileOfSize(ARTWORK_CAP_BYTES + 1)] },
    });

    // The refusal names the limit, in an assertive region — the user has to be
    // told WHICH limit or "pick a smaller file" is unactionable.
    const notice = await screen.findByRole("alert");
    expect(notice).toHaveTextContent(/over 8 MB/i);
    expect(notice).toHaveTextContent(/pick a smaller file/i);
    // Nothing left the browser, and nothing is pretending it succeeded.
    expect(puts).toBe(0);
    expect(screen.queryByText("Artwork updated.")).not.toBeInTheDocument();

    // The banner is not sticky: a legal pick clears it and goes through.
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFile()] },
    });
    await waitFor(() => expect(puts).toBe(1));
    await waitFor(() =>
      expect(screen.queryByText(/over 8 MB/i)).not.toBeInTheDocument(),
    );
  });

  test("a pick of exactly 8 MB is accepted — the server refuses only ABOVE the cap", async () => {
    // Boundary control for the test above. The route compares
    // `len(data) > _MAX_ARTWORK_BYTES`, so a file AT the cap is legal; a client
    // guard using `>=` would refuse an upload the server would have taken, and
    // this is the only test that catches it. It also kills an "always refuse"
    // mutant of the guard.
    let puts = 0;
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.put(`${BASE}/artwork`, () => {
        puts += 1;
        return HttpResponse.json({
          ...detail([track(1, "Alpha")]),
          artwork_hash: "newhash",
        });
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(screen.getByRole("button", { name: /edit artwork/i }));
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFileOfSize(ARTWORK_CAP_BYTES, "exact.png")] },
    });
    await waitFor(() => expect(puts).toBe(1));
    expect(screen.queryByText(/over 8 MB/i)).not.toBeInTheDocument();
  });

  test("a client refusal REPLACES a prior server error rather than stacking on it", async () => {
    // Two red banners saying different things about the same picker is a
    // worse answer than one. The pick handler resets the mutation, so exactly
    // one alert is on screen at any moment — `getByRole` (singular) is the
    // assertion: it throws if the 415 banner survived beside the new one.
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.put(`${BASE}/artwork`, () =>
        HttpResponse.json(
          { detail: "Unsupported image type (JPEG or PNG only)" },
          { status: 415 },
        ),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(screen.getByRole("button", { name: /edit artwork/i }));
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFile()] },
    });
    expect(await screen.findByText(/unsupported image type/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFileOfSize(ARTWORK_CAP_BYTES + 1)] },
    });
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(/over 8 MB/i),
    );
    expect(
      screen.queryByText(/unsupported image type/i),
    ).not.toBeInTheDocument();
  });

  test("surfaces the server's message when the image type is rejected (415)", async () => {
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.put(`${BASE}/artwork`, () =>
        HttpResponse.json(
          { detail: "Unsupported image type (JPEG or PNG only)" },
          { status: 415 },
        ),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");
    await userEvent.click(
      screen.getByRole("button", { name: /edit artwork/i }),
    );
    fireEvent.change(screen.getByLabelText(/upload artwork image/i), {
      target: { files: [makeImageFile("art.png", "image/png")] },
    });
    expect(
      await screen.findByText(/unsupported image type/i),
    ).toBeInTheDocument();
  });

  test("Match is offered on pending, unavailable and not-in-Plex rows, not on a clean one", async () => {
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([
            track(1, "Clean"),
            track(2, "Missed"),
            track(3, "Gone", false),
            pendingTrack("u4", "Ghost"),
          ]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 1,
              missing_tracks: [
                {
                  item_id: 2,
                  title: "Missed",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Clean");
    // A healthy, placed row keeps no action - 61 identical buttons down a
    // healthy playlist is noise.
    expect(screen.queryByRole("button", { name: /match clean/i })).toBeNull();
    // Everything that needs attention gets one.
    expect(
      screen.getByRole("button", { name: /match missed/i }),
    ).toBeInTheDocument();
    // `track(3, "Gone", false)` is available:false with a non-empty title, so
    // `displayTitle` (PlaylistDetailPage.tsx:73-75) returns "Gone", not
    // "(removed track)" - that fallback only fires on an EMPTY title.
    expect(
      screen.getByRole("button", { name: /match gone/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /match ghost/i }),
    ).toBeInTheDocument();
  });

  test("re-pointing a resolved row says it replaces the track and announces that", async () => {
    let patchBody: unknown = null;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({
          ...detail([track(2, "Missed")]),
          plex: {
            admin: {
              rating_key: "500",
              status: "partial",
              missing: 1,
              missing_tracks: [
                {
                  item_id: 2,
                  title: "Missed",
                  albumartist: "A",
                  album: "B",
                  reason: "not_found",
                },
              ],
              synced_at: "2026-08-15T10:00:00+00:00",
              error: null,
            },
          },
        }),
      ),
      http.get(SEARCH, () =>
        HttpResponse.json(
          trackSearchPage([
            {
              id: 77,
              title: "Other copy",
              artist: "Real",
              album: "Disc",
              album_id: 3,
              duration_seconds: 180,
            },
          ]),
        ),
      ),
      http.patch(`${BASE}/entries/u2`, async ({ request }) => {
        patchBody = await request.json();
        return HttpResponse.json(detail([track(77, "Other copy")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Missed");
    await userEvent.click(
      screen.getByRole("button", { name: /match missed/i }),
    );

    // The picker says what the pick will DO on a row that already has a track:
    // it replaces it and keeps the slot. It must not imply a row is added.
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        "Search your library and pick the track this row should point to instead. It replaces the current track and keeps its position.",
      ),
    ).toBeInTheDocument();

    await userEvent.type(within(dialog).getByRole("textbox"), "Other");
    await userEvent.click(
      await within(dialog).findByRole("button", { name: /select other copy/i }),
    );

    await waitFor(() => expect(patchBody).toEqual({ item_id: 77 }));
    // The live region announces a REPLACEMENT, not a first match.
    expect(
      await screen.findByText(
        (content) =>
          words(content) === "Replaced the track; the row kept its position",
      ),
    ).toBeInTheDocument();
  });

  // The mirror of the test above, and the one that pins `armedReplaces`'s OTHER
  // branch. Without it, widening the flag to `armed !== null` — i.e. "any armed
  // row replaces" — passes the whole suite, and every pending row starts
  // claiming it replaced a track it never had.
  test("a pending row is told it is being matched, not that a track is being replaced", async () => {
    let patchBody: unknown = null;
    server.use(
      http.get(BASE, () =>
        HttpResponse.json(
          detail([pendingTrack("u1", "Lost", { artist: "X" })]),
        ),
      ),
      http.get(SEARCH, () =>
        HttpResponse.json(
          trackSearchPage([
            {
              id: 55,
              title: "Found",
              artist: "Real",
              album: "Disc",
              album_id: 3,
              duration_seconds: 180,
            },
          ]),
        ),
      ),
      http.patch(`${BASE}/entries/u1`, async ({ request }) => {
        patchBody = await request.json();
        return HttpResponse.json(detail([track(55, "Found")]));
      }),
    );
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Lost");
    await userEvent.click(screen.getByRole("button", { name: /match lost/i }));

    // A pending row has no track behind it, so the picker must use the MATCH
    // wording: this slot gains a track, it does not swap one out.
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText("Match to a library track"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Search your library and pick the track this entry should point to.",
      ),
    ).toBeInTheDocument();
    expect(
      within(dialog).queryByText(/replaces the current track/i),
    ).not.toBeInTheDocument();

    await userEvent.type(within(dialog).getByRole("textbox"), "Found");
    await userEvent.click(
      await within(dialog).findByRole("button", { name: /select found/i }),
    );

    await waitFor(() => expect(patchBody).toEqual({ item_id: 55 }));
    // …and the live region announces a MATCH, not a replacement.
    expect(
      await screen.findByText(
        (content) => words(content) === "Matched the track to your library",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(
        (content) =>
          words(content) === "Replaced the track; the row kept its position",
      ),
    ).not.toBeInTheDocument();
  });

  /** This page + a "Road trip" source to merge from, with the merge itself
   * answering `result`. The counts in `result` are deliberately free of the
   * fixtures: the announcement must quote the SERVER, never recount. */
  function serveMerge(result: {
    added: number;
    skipped_duplicates: number;
    source_deleted: boolean;
  }) {
    const LIST = `${window.location.origin}/api/playlists`;
    const SOURCE = "b".repeat(32);
    const listed = (id: string, name: string, trackCount: number) => ({
      id,
      name,
      description: "",
      track_count: trackCount,
      pending_count: 0,
      target_plex_users: [],
      sync_to_owner: true,
      plex: {},
      created_at: "2026-08-16T00:00:00+00:00",
      updated_at: "2026-08-16T00:00:00+00:00",
      artwork_hash: null,
      cover_album_ids: [],
    });
    server.use(
      http.get(BASE, () => HttpResponse.json(detail([track(1, "Alpha")]))),
      http.get(LIST, () =>
        HttpResponse.json([
          listed(ID, "Late night", 1),
          listed(SOURCE, "Road trip", 2),
        ]),
      ),
      http.get(`${LIST}/${SOURCE}`, () =>
        HttpResponse.json({
          ...detail([track(9, "Nine")], "Road trip"),
          id: SOURCE,
        }),
      ),
      http.post(`${BASE}/merge`, () =>
        HttpResponse.json({
          playlist: detail([track(1, "Alpha"), track(9, "Nine")]),
          ...result,
        }),
      ),
    );
  }

  /** Open the merge dialog, pick "Road trip", commit. */
  async function mergeRoadTrip() {
    renderWithProviders(<PlaylistDetailPage />, {
      route: `/playlists/${ID}`,
      path: "/playlists/:playlistId",
    });
    await screen.findByText("Alpha");

    await userEvent.click(
      screen.getByRole("button", { name: /merge another playlist/i }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /road trip/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^merge$/i }));
  }

  test("merging another playlist announces the counts the server returned", async () => {
    serveMerge({ added: 4, skipped_duplicates: 2, source_deleted: false });

    await mergeRoadTrip();

    expect(
      await screen.findByText(
        (content) =>
          words(content) ===
          "Merged Road trip: added 4 tracks, skipped 2 already here. Sync to Plex to push the change.",
      ),
    ).toBeInTheDocument();
    expect(await screen.findByText("Nine")).toBeInTheDocument();
  });

  test("a merge that deleted the source says so, and counts one track in the singular", async () => {
    // The two clauses the counts-quoting test above never reaches: the ticked
    // "delete afterwards" outcome, and the singular "track" for added === 1.
    // Skipping stays at 0, so the middle clause is correctly absent.
    serveMerge({ added: 1, skipped_duplicates: 0, source_deleted: true });

    await mergeRoadTrip();

    expect(
      await screen.findByText(
        (content) =>
          words(content) ===
          "Merged Road trip: added 1 track, and deleted Road trip. Sync to Plex to push the change.",
      ),
    ).toBeInTheDocument();
  });
});
