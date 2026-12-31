import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { AlbumDetail, Track } from "@/api/useAlbum";
import type { LyricsBackfillStatus } from "@/api/useLyricsBackfill";
import { AlbumDetailPage } from "@/pages/albums/AlbumDetailPage";

/** A tracklist row at the wire shape — every field the contract requires. */
function track(id: number, title: string, overrides: Partial<Track> = {}): Track {
  return {
    id, title, track: id, disc: 1, duration_seconds: 100, artist: "Radiohead",
    mb_trackid: `t${id}`, has_lyrics: false, instrumental: false, lyrics_file_only: false, ...overrides,
  };
}

const baseAlbum: AlbumDetail = {
  id: 7, album_artist: "Radiohead", title: "In Rainbows", year: 2007,
  track_count: 2, genre: "Rock", mb_albumid: "rel-1",
  outside_library: null,
  tracks: [track(1, "15 Step", { has_lyrics: true }), track(2, "Bodysnatchers")],
};
/** 1 track with lyrics, 2 genuinely missing, 1 instrumental. */
function mixedAlbum(): AlbumDetail {
  return {
    ...baseAlbum,
    track_count: 4,
    tracks: [
      track(1, "15 Step", { has_lyrics: true }),
      track(2, "Bodysnatchers"),
      track(3, "Nude"),
      track(4, "Videotape", { instrumental: true }),
    ],
  };
}

// Swapped per test — the useAlbum mock reads it at render time — reset in beforeEach.
let album: AlbumDetail = baseAlbum;

const idleStatus: LyricsBackfillStatus = {
  phase: "idle", job_id: null, total: 0, processed: 0, found: 0,
  instrumental: 0, not_found: 0, failed: 0, skipped: 0, current: null,
  writes_enabled: false, error: null, album_id: null, scope_label: "library",
};
let statusData: LyricsBackfillStatus = idleStatus;

const mutateMock = vi.fn();
let startState: {
  mutate: typeof mutateMock;
  isPending: boolean;
  isError: boolean;
  error: Error | null;
} = { mutate: mutateMock, isPending: false, isError: false, error: null };

vi.mock("@/api/useAlbum", async (orig) => {
  const actual = await orig<typeof import("@/api/useAlbum")>();
  return { ...actual, useAlbum: () => ({ data: album, isPending: false, isError: false }) };
});
vi.mock("@/api/useAlbumMissing", async (orig) => {
  const actual = await orig<typeof import("@/api/useAlbumMissing")>();
  return { ...actual, useAlbumMissing: () => ({ data: undefined, fetchStatus: "idle" }) };
});
vi.mock("@/api/useAlbumLyrics", async (orig) => {
  const actual = await orig<typeof import("@/api/useAlbumLyrics")>();
  return {
    ...actual,
    useStartAlbumLyricsFetch: () => startState,
  };
});
vi.mock("@/api/useLyricsBackfill", () => ({
  useLyricsBackfillStatus: () => ({ data: statusData }),
  useStopLyricsBackfill: () => ({ mutate: vi.fn(), isPending: false }),
}));

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/albums/7"]}>
        <Routes>
          <Route path="/albums/:albumId" element={<AlbumDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AlbumDetailPage lyrics", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    album = baseAlbum;
    statusData = idleStatus;
    startState = { mutate: mutateMock, isPending: false, isError: false, error: null };
  });

  it("shows a lyrics indicator per track and a coverage summary", async () => {
    await renderPage();
    // one track has lyrics, one doesn't -> "1 of 2"
    expect(await screen.findByText(/1 of 2 tracks have lyrics/i)).toBeInTheDocument();
    // sr-only state text (the MissingTrackRow idiom): the cell carries real
    // hidden text now, not an aria-label on a bare svg/span — so the query is
    // getByText, not getByLabelText.
    expect(screen.getByText("Has lyrics")).toBeInTheDocument();
    expect(screen.getByText("No lyrics")).toBeInTheDocument();
  });

  it("fires the per-album fetch when the button is clicked", async () => {
    const user = userEvent.setup();
    await renderPage();
    await user.click(screen.getByRole("button", { name: /fetch missing lyrics/i }));
    expect(mutateMock).toHaveBeenCalledTimes(1);
  });

  it("surfaces a per-album fetch error", async () => {
    startState = {
      mutate: mutateMock, isPending: false, isError: true,
      error: new Error("A library operation is in progress"),
    };
    await renderPage();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/library operation is in progress/i);
  });

  it("marches with live progress while THIS album's job runs", async () => {
    statusData = {
      ...idleStatus, phase: "running", album_id: 7, scope_label: "Radiohead — In Rainbows",
      processed: 3, total: 12, found: 2,
    };
    await renderPage();
    expect(await screen.findByText(/Fetching lyrics… 3 \/ 12 · found 2/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /stop/i })).toBeInTheDocument();
  });

  it("names instrumentals live so an all-instrumental album doesn't read as a stall", async () => {
    statusData = {
      ...idleStatus, phase: "running", album_id: 7, scope_label: "Radiohead — In Rainbows",
      processed: 3, total: 12, found: 0, instrumental: 3,
    };
    await renderPage();
    expect(
      await screen.findByText(/Fetching lyrics… 3 \/ 12 · found 0 · instrumental 3/),
    ).toBeInTheDocument();
  });

  it("tallies instrumentals apart from misses when this album's job ends", async () => {
    statusData = {
      ...idleStatus, phase: "done", album_id: 7, scope_label: "Radiohead — In Rainbows",
      processed: 7, total: 7, found: 1, instrumental: 4, not_found: 2,
    };
    await renderPage();
    expect(
      await screen.findByText(/^Last fetch: 1 added · 4 instrumental · 2 none · 0 failed/),
    ).toBeInTheDocument();
  });

  // Tracks flagged instrumental before this run are skipped, not re-searched.
  // Without a skipped counter the whole run reports zeros and reads as broken.
  it("reports skips so an already-flagged album doesn't come back all zeros", async () => {
    statusData = {
      ...idleStatus, phase: "done", album_id: 7, scope_label: "Radiohead — In Rainbows",
      processed: 5, total: 5, skipped: 5,
    };
    await renderPage();
    expect(await screen.findByText(/^Last fetch: 0 added .* 5 skipped/)).toBeInTheDocument();
  });

  // An instrumental track is an answer, not a gap — no fetch re-searches one, so
  // counting it as missing would offer work that does nothing.
  it("leaves instrumental tracks out of the fetch count", async () => {
    album = mixedAlbum();
    await renderPage();
    expect(
      await screen.findByRole("button", { name: /fetch missing lyrics \(2\)/i }),
    ).toBeInTheDocument();
  });

  it("names the instrumentals so the coverage line still adds up", async () => {
    album = mixedAlbum();
    await renderPage();
    expect(
      await screen.findByText(/1 of 4 tracks have lyrics · 1 instrumental/),
    ).toBeInTheDocument();
  });

  it("offers nothing to fetch on an all-instrumental album", async () => {
    album = {
      ...baseAlbum,
      tracks: [
        track(1, "Treefingers", { instrumental: true }),
        track(2, "Hunting Bears", { instrumental: true }),
      ],
    };
    await renderPage();
    expect(await screen.findByText(/0 of 2 tracks have lyrics/)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /fetch missing lyrics/i }),
    ).not.toBeInTheDocument();
  });

  it("marks an instrumental row instead of showing it as a lyrics gap", async () => {
    album = mixedAlbum();
    await renderPage();
    const row = (await screen.findByText("Videotape")).closest("tr") as HTMLElement;
    expect(within(row).getByText("instrumental")).toBeInTheDocument();
    expect(within(row).queryByText("No lyrics")).not.toBeInTheDocument();
    expect(within(row).queryByText("Has lyrics")).not.toBeInTheDocument();
    // A track that simply has none found still reads as a gap.
    const gap = screen.getByText("Nude").closest("tr") as HTMLElement;
    expect(within(gap).getByText("No lyrics")).toBeInTheDocument();
    expect(within(gap).queryByText("instrumental")).not.toBeInTheDocument();
  });

  it("leaves a track that has lyrics unmarked", async () => {
    album = mixedAlbum();
    await renderPage();
    const row = (await screen.findByText("15 Step")).closest("tr") as HTMLElement;
    expect(within(row).getByText("Has lyrics")).toBeInTheDocument();
    expect(within(row).queryByText("instrumental")).not.toBeInTheDocument();
  });

  // The contract forbids both flags at once. Should one ever slip through, real
  // lyrics win: the row can't claim both, and the three buckets have to keep
  // partitioning the tracklist or the coverage line stops adding up.
  it("treats a track flagged both ways as one that has lyrics", async () => {
    album = {
      ...baseAlbum,
      tracks: [
        track(1, "15 Step", { has_lyrics: true, instrumental: true }),
        track(2, "Bodysnatchers"),
      ],
    };
    await renderPage();
    expect(await screen.findByText("1 of 2 tracks have lyrics")).toBeInTheDocument();
    const row = screen.getByText("15 Step").closest("tr") as HTMLElement;
    expect(within(row).getByText("Has lyrics")).toBeInTheDocument();
    expect(within(row).queryByText("instrumental")).not.toBeInTheDocument();
  });
});
