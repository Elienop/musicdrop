import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, test } from "vitest";

import { PlaylistsPage } from "@/pages/playlists/PlaylistsPage";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/msw-server";

const URL = `${window.location.origin}/api/playlists`;

function playlist(over: Partial<Record<string, unknown>> = {}) {
  return {
    id: "a".repeat(32),
    name: "Late night",
    description: "",
    track_count: 3,
    target_plex_users: [],
    sync_to_owner: true,
    created_at: "2026-06-06T00:00:00+00:00",
    updated_at: "2026-06-06T00:00:00+00:00",
    artwork_hash: null,
    cover_album_ids: [],
    ...over,
  };
}

describe("PlaylistsPage", () => {
  test("renders the page h1 with the live count in the header meta", async () => {
    server.use(http.get(URL, () => HttpResponse.json([playlist()])));
    renderWithProviders(<PlaylistsPage />);
    const h1 = screen.getByRole("heading", { level: 1, name: "Playlists" });
    expect(h1).toHaveAttribute("tabindex", "-1");
    expect(await screen.findByText("1 playlist")).toBeInTheDocument();
  });

  test("renders the playlist list", async () => {
    server.use(http.get(URL, () => HttpResponse.json([playlist()])));
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("Late night")).toBeInTheDocument();
    expect(screen.getByText(/3 tracks/i)).toBeInTheDocument();
  });

  test("a playlist with album covers shows a collage on its row", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([playlist({ cover_album_ids: [11, 22] })]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    await screen.findByText("Late night");
    const collage = document.querySelector(
      '[data-slot="playlist-cover-collage"]',
    );
    expect(collage).not.toBeNull();
    expect(collage?.querySelectorAll("img")).toHaveLength(2);
  });

  test("empty state when there are no playlists", async () => {
    server.use(http.get(URL, () => HttpResponse.json([])));
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText(/no playlists yet/i)).toBeInTheDocument();
    expect(screen.getByText("0 playlists")).toBeInTheDocument();
  });

  test("failed load shows the error state with a working Retry", async () => {
    let calls = 0;
    server.use(
      http.get(URL, () => {
        calls += 1;
        return calls === 1
          ? new HttpResponse(null, { status: 500 })
          : HttpResponse.json([playlist()]);
      }),
    );
    renderWithProviders(<PlaylistsPage />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/couldn.t load playlists/i);
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("Late night")).toBeInTheDocument();
  });

  test("creates a playlist via the dialog", async () => {
    const created = playlist({
      id: "b".repeat(32),
      name: "Workout",
      track_count: 0,
    });
    let posted = false;
    server.use(
      http.get(URL, () => HttpResponse.json(posted ? [created] : [])),
      http.post(URL, async () => {
        posted = true;
        return HttpResponse.json(created);
      }),
    );
    renderWithProviders(<PlaylistsPage />);
    await screen.findByText(/no playlists yet/i);

    await userEvent.click(
      screen.getByRole("button", { name: /new playlist/i }),
    );
    await userEvent.type(screen.getByLabelText(/name/i), "Workout");
    await userEvent.click(screen.getByRole("button", { name: /^create$/i }));

    expect(await screen.findByText("Workout")).toBeInTheDocument();
  });

  test("the Import button navigates to the import flow", async () => {
    server.use(http.get(URL, () => HttpResponse.json([])));
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/playlists"]}>
          <Routes>
            <Route path="/playlists" element={<PlaylistsPage />} />
            <Route path="/playlists/import" element={<div>Import flow</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findByText(/no playlists yet/i);

    await userEvent.click(screen.getByRole("link", { name: /import/i }));

    expect(await screen.findByText("Import flow")).toBeInTheDocument();
  });

  test("a synced playlist shows a 'Synced' badge on its row", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            plex: {
              admin: {
                status: "ok",
                missing: 0,
                missing_tracks: [],
                synced_at: "2026-06-08T00:00:00+00:00",
              },
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("Synced")).toBeInTheDocument();
    expect(screen.getByText(/3 tracks/i)).toBeInTheDocument();
  });

  test("a failed sync shows its error text on the row", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            plex: {
              admin: {
                status: "failed",
                missing: 3,
                missing_tracks: [],
                error: "Rate limited by Plex",
                synced_at: null,
              },
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("Rate limited by Plex")).toBeInTheDocument();
  });

  test("a partial sync says 'N not on the Plex copy' and never 're-sync to see which'", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            plex: {
              admin: {
                status: "partial",
                missing: 2,
                missing_tracks: [], // always empty on the list wire
                synced_at: null,
              },
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(
      await screen.findByText("2 not on the Plex copy"),
    ).toBeInTheDocument();
    // The detail-wire phrase is false here (opening the playlist shows the
    // misses; no re-sync needed), so it must never appear on a list row.
    expect(screen.queryByText(/re-sync to see which/i)).not.toBeInTheDocument();
  });

  /** One target's state on the list wire: `missing_tracks` is always empty
   * there, but the tally and the count are kept. */
  function listState(
    status: string,
    missing: number,
    matched: number,
    rating_key: string | null = null,
  ) {
    return {
      rating_key,
      status,
      missing,
      missing_tracks: [],
      matched_by: { path: matched, artist_title: 0, album_length: 0 },
      synced_at: null,
    };
  }

  const SYNCED = listState("ok", 0, 3, "9001");

  // The admin's empty sync is the playlist's own outcome, so its words stand.
  // On the list wire the tally alone tells "nothing matched" apart (an admin
  // empty never has a hidden match: the admin skips the share lookup).
  test.each([
    { rating_key: null, label: "No matching tracks; nothing sent to Plex" },
    { rating_key: "9003", label: "No matching tracks; Plex copy left as is" },
  ])("an admin empty that matched nothing reads '$label'", async ({ rating_key, label }) => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([playlist({ plex: { admin: listState("empty", 3, 0, rating_key) } })]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText(label)).toBeInTheDocument();
  });

  test("an admin warning keeps its own words beside a synced account", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({ plex: { admin: listState("partial", 2, 1, "9001"), "1002": SYNCED } }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("2 not on the Plex copy")).toBeInTheDocument();
    expect(screen.queryByText(/need(s)? attention/)).not.toBeInTheDocument();
  });

  // One shared-with account's outcome is not the playlist's: a label-restricted
  // account on most playlists would otherwise put "None shared…" on most rows
  // while the owner's copy synced. Counted, it says only that one needs a look.
  test.each([
    { what: "a share that hid every match", state: listState("empty", 3, 3), words: /none shared/i },
    { what: "hidden matches and tracks Plex lacks", state: listState("empty", 3, 1, "9003"), words: /nothing sent/i },
    { what: "a partial copy", state: listState("partial", 2, 3, "9003"), words: /not on the plex copy/i },
  ])("a lone account warning ($what) is counted, not quoted", async ({ state, words }) => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([playlist({ plex: { admin: SYNCED, "1002": state } })]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("1 account needs attention")).toBeInTheDocument();
    expect(screen.queryByText(words)).not.toBeInTheDocument();
    expect(screen.queryByText("Synced")).not.toBeInTheDocument();
  });

  // The owner's own copy is optional: a playlist synced only to shared
  // accounts has no "admin" entry at all, and its row must still be honest.
  test("a playlist synced only to a shared account reads as synced", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([playlist({ sync_to_owner: false, plex: { "1002": SYNCED } })]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("Synced")).toBeInTheDocument();
    expect(screen.queryByText(/not synced/i)).not.toBeInTheDocument();
  });

  test("the only copy's warning keeps its own words, owner or not", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({ sync_to_owner: false, plex: { "1002": listState("partial", 2, 3, "9003") } }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("2 not on the Plex copy")).toBeInTheDocument();
    expect(screen.queryByText(/need(s)? attention/)).not.toBeInTheDocument();
  });

  test("an unticked owner's copy beside another is counted, not quoted", async () => {
    // Its copy is removed at the next sync, so its words no longer speak for
    // the playlist; the shared account's copy does.
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            sync_to_owner: false,
            plex: { admin: listState("partial", 2, 1, "9001"), "1002": SYNCED },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("1 account needs attention")).toBeInTheDocument();
    expect(screen.queryByText("2 not on the Plex copy")).not.toBeInTheDocument();
  });

  test("a status that wraps keeps its icon on the first line", async () => {
    // A long label wraps (an account name at 375px). Centred, the icon sat on
    // the middle line of three; it is top-aligned, in a box one line tall, so
    // it centres on the first line at whatever text size the line inherits.
    // jsdom has no layout, so the two classes that do it are what is pinned.
    server.use(
      http.get(URL, () =>
        HttpResponse.json([playlist({ plex: { admin: listState("partial", 2, 1, "9001") } })]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    const line = await screen.findByText("2 not on the Plex copy");
    expect(line).toHaveClass("items-start");
    expect(line).not.toHaveClass("items-center");
    const iconBox = line.querySelector("svg")?.parentElement;
    expect(iconBox).toHaveClass("h-lh", "items-center");
  });

  test("several warned targets keep the plural count", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            plex: {
              admin: listState("partial", 1, 2, "9001"),
              "1002": listState("empty", 3, 3),
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("2 accounts need attention")).toBeInTheDocument();
  });

  test("an out-of-date playlist beats its ok status", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            updated_at: "2026-06-07T00:00:00+00:00",
            plex: {
              admin: {
                status: "ok",
                missing: 0,
                missing_tracks: [],
                synced_at: "2026-06-05T00:00:00+00:00", // before updated_at
              },
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(await screen.findByText("Out of date; re-sync")).toBeInTheDocument();
    expect(screen.queryByText("Synced")).not.toBeInTheDocument();
  });

  test("a playlist with no Plex state shows no sync badge at all", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist(), // no plex field at all
          playlist({ plex: {} }), // present but empty
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    expect(
      (await screen.findAllByText(/tracks/i)).length,
    ).toBeGreaterThanOrEqual(1);
    // A muted "Not synced" on quiet rows would be noise — none of these may show.
    expect(screen.queryByText("Synced")).not.toBeInTheDocument();
    expect(screen.queryByText("Not synced")).not.toBeInTheDocument();
    expect(screen.queryByText(/re-sync/i)).not.toBeInTheDocument();
  });

  test("a failed fan-out target is surfaced even when the admin copy is synced", async () => {
    server.use(
      http.get(URL, () =>
        HttpResponse.json([
          playlist({
            plex: {
              admin: {
                status: "ok",
                missing: 0,
                missing_tracks: [],
                synced_at: "2026-06-08T00:00:00+00:00",
              },
              // A non-admin fan-out target — a Plex user id, not 'admin'.
              "u-42": {
                status: "failed",
                missing: 1,
                missing_tracks: [],
                error: "Token expired",
                synced_at: null,
              },
            },
          }),
        ]),
      ),
    );
    renderWithProviders(<PlaylistsPage />);
    // The bad fan-out target must not be masked by the healthy admin copy.
    expect(await screen.findByText("Token expired")).toBeInTheDocument();
    expect(screen.queryByText("Synced")).not.toBeInTheDocument();
  });
});
