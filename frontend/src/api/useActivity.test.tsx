import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { vi } from "vitest";

import type { AcquisitionQueueStatus } from "@/api/useAcquisitionStatus";
import type { ActiveImportStatus } from "@/api/useActiveImport";
import type { ArtistArtBackfillStatus } from "@/api/useArtistArt";
import type { DiskSyncStatus } from "@/api/useDiskSync";
import type { LyricsBackfillStatus } from "@/api/useLyricsBackfill";
import type { ReorganizeBackfillStatus } from "@/api/useReorganize";
import { useActivity, useActivityDismissals } from "@/api/useActivity";

const idleImport: ActiveImportStatus = {
  active: false,
  origin: "manual",
  needs_review_count: 0,
};
const idleAcquisition: AcquisitionQueueStatus = {
  phase: "idle", queued: 0, current: null, processed: 0,
  set_aside: 0, failed: 0, error: null, inbox_pending: 0,
};
const idleLyrics: LyricsBackfillStatus = {
  phase: "idle", job_id: null, total: 0, processed: 0, found: 0,
  instrumental: 0, not_found: 0, failed: 0, skipped: 0, current: null,
  writes_enabled: false, error: null, album_id: null, scope_label: "library",
};
const idleArtistArt: ArtistArtBackfillStatus = {
  phase: "idle", job_id: null, total: 0, processed: 0, written: 0,
  skipped: 0, failed: 0, current: null, error: null, artist: null,
  scope_label: "library",
};
const idleReorganize: ReorganizeBackfillStatus = {
  phase: "idle", job_id: null, scope: null, total: 0, processed: 0,
  moved: 0, skipped: 0, failed: 0, orphans_trashed: 0, playlists_reexported: 0,
  current: null, error: null,
  artist: null, album_id: null, scope_label: "library", failures: [],
  finished_at: null,
};
const idleDiskSync: DiskSyncStatus = {
  phase: "idle", job_id: null, total: 0, processed: 0, removed: 0, updated: 0,
  unchanged: 0, read_errors: 0, emptied_albums: 0, playlists_reexported: 0,
  current: null, error: null, failures: [],
};

let importData: ActiveImportStatus = idleImport;
let acquisitionData: AcquisitionQueueStatus = idleAcquisition;
let lyricsData: LyricsBackfillStatus = idleLyrics;
let artistArtData: ArtistArtBackfillStatus = idleArtistArt;
let reorganizeData: ReorganizeBackfillStatus = idleReorganize;
let diskSyncData: DiskSyncStatus = idleDiskSync;

vi.mock("@/api/useActiveImport", () => ({
  useActiveImport: () => ({ data: importData }),
}));
vi.mock("@/api/useAcquisitionStatus", () => ({
  useAcquisitionStatus: () => ({ data: acquisitionData }),
}));
vi.mock("@/api/useLyricsBackfill", () => ({
  useLyricsBackfillStatus: () => ({ data: lyricsData }),
}));
vi.mock("@/api/useArtistArt", () => ({
  useArtistArtBackfillStatus: () => ({ data: artistArtData }),
}));
vi.mock("@/api/useReorganize", () => ({
  useReorganizeStatus: () => ({ data: reorganizeData }),
}));
vi.mock("@/api/useDiskSync", () => ({
  useDiskSyncStatus: () => ({ data: diskSyncData }),
}));

const DISMISSED_KEY = "md.activity.dismissed";

function storedDismissals(): unknown {
  return JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? "[]");
}

/** Run `body` with `localStorage` replaced by `descriptor`, then restore it. */
function withLocalStorage(descriptor: PropertyDescriptor, body: () => void) {
  const original = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    ...descriptor,
  });
  try {
    body();
  } finally {
    if (original) {
      Object.defineProperty(globalThis, "localStorage", original);
    }
  }
}

function renderActivity() {
  return renderHook(() => ({
    activity: useActivity(),
    dismissals: useActivityDismissals(),
  }));
}

describe("useActivity", () => {
  beforeEach(() => {
    importData = idleImport;
    acquisitionData = idleAcquisition;
    lyricsData = idleLyrics;
    artistArtData = idleArtistArt;
    reorganizeData = idleReorganize;
    diskSyncData = idleDiskSync;
    localStorage.clear();
  });

  it("returns no rows and zero running when everything is idle", () => {
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([]);
    expect(result.current.activity.runningCount).toBe(0);
  });

  it("maps a running manual import to a running row with a job deep link", () => {
    importData = {
      active: true, job_id: "j1", origin: "manual", needs_review_count: 2,
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "import:j1",
        kind: "import",
        label: "Import",
        state: "running",
        countsText: "2 awaiting review",
        href: "/import?job=j1",
      },
    ]);
    expect(result.current.activity.runningCount).toBe(1);
  });

  it("a sweep-origin import renders the sweep row with counters", () => {
    importData = {
      active: true,
      job_id: "s1",
      origin: "sweep",
      needs_review_count: 0,
      sweep: {
        processed: 412,
        auto_applied: 268,
        banked: 144,
        skipped_known: 9,
        current_folder: "/library/Adele",
        stopped: false,
      },
    };
    const { result } = renderActivity();
    const row = result.current.activity.rows.find((r) => r.kind === "import");
    expect(row?.label).toBe("Sweep & bank");
    expect(row?.scope).toBe("/library/Adele");
    expect(row?.state).toBe("running");
    expect(row?.countsText).toBe("412 processed · 144 banked");
    expect(row?.href).toBe("/import?job=s1");
  });

  it("suppresses the import row for inbox-origin imports — the acquisition row owns it", () => {
    importData = {
      active: true, job_id: "j2", origin: "inbox", needs_review_count: 0,
    };
    acquisitionData = {
      ...idleAcquisition, phase: "running", queued: 3, current: "Drop One",
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "acquisition:queue",
        kind: "acquisition",
        label: "Importing from slskd",
        scope: "Drop One",
        state: "running",
        countsText: "3 queued",
        href: "/review",
      },
    ]);
    expect(result.current.activity.runningCount).toBe(1);
  });

  it("maps a running library lyrics backfill with progress, and an album-scoped fetch with an album link", () => {
    lyricsData = {
      ...idleLyrics, phase: "running", job_id: "L1", processed: 3, total: 10,
    };
    const { result, rerender } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "lyrics:L1",
        kind: "lyrics",
        label: "Lyrics backfill",
        scope: "library",
        state: "running",
        progress: { done: 3, total: 10 },
        href: "/settings/metadata",
      },
    ]);

    lyricsData = {
      ...idleLyrics, phase: "running", job_id: "L2", processed: 1, total: 9,
      album_id: 7, scope_label: "Radiohead — In Rainbows",
    };
    rerender();
    expect(result.current.activity.rows[0]).toMatchObject({
      id: "lyrics:L2",
      label: "Fetching lyrics",
      scope: "Radiohead — In Rainbows",
      href: "/albums/7",
    });
  });

  it("keeps terminal done rows while the hook reports them, with nonzero outcome counts", () => {
    lyricsData = {
      ...idleLyrics, phase: "done", job_id: "L1", total: 10, processed: 10,
      found: 5, instrumental: 4, skipped: 2,
    };
    reorganizeData = {
      ...idleReorganize, phase: "running", job_id: "r1",
      processed: 4, total: 11, scope_label: "library",
    };
    const { result } = renderActivity();
    const states = result.current.activity.rows.map((r) => r.state);
    expect(states).toEqual(["done", "running"]);
    // Instrumentals sit beside found, never folded into the miss count.
    expect(result.current.activity.rows[0]?.countsText).toBe(
      "5 found · 4 instrumental · 2 skipped",
    );
    expect(result.current.activity.runningCount).toBe(1);
  });

  it("maps a running disk sync with progress, and a done sync with outcome counts", () => {
    diskSyncData = {
      ...idleDiskSync, phase: "running", job_id: "d1", processed: 120, total: 600,
    };
    const { result, rerender } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "disk-sync:d1",
        kind: "disk-sync",
        label: "Disk sync",
        scope: "library",
        state: "running",
        progress: { done: 120, total: 600 },
        href: "/settings/beets",
      },
    ]);

    diskSyncData = {
      ...idleDiskSync, phase: "done", job_id: "d1", total: 600, processed: 600,
      removed: 2, updated: 1, emptied_albums: 1, read_errors: 3,
      playlists_reexported: 1,
    };
    rerender();
    // The singular forms: N = 1 is the common case for a one-album operation,
    // so "1 album pruned" / "1 playlist re-exported" are pinned here.
    expect(result.current.activity.rows[0]).toMatchObject({
      state: "done",
      countsText:
        "2 removed · 1 updated · 1 album pruned · 3 read errors · 1 playlist re-exported",
    });
  });

  it("carries the playlists a reorganize re-exported in its done-row counts", () => {
    reorganizeData = {
      ...idleReorganize, phase: "done", job_id: "r1", total: 8, processed: 8,
      moved: 8, orphans_trashed: 1, playlists_reexported: 2,
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows[0]).toMatchObject({
      state: "done",
      countsText: "8 moved · 1 cleaned up · 2 playlists re-exported",
    });
  });

  it("carries the playlists a disk sync re-exported in its done-row counts", () => {
    diskSyncData = {
      ...idleDiskSync, phase: "done", job_id: "d1", total: 600, processed: 600,
      removed: 2, updated: 1, playlists_reexported: 4,
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows[0]).toMatchObject({
      state: "done",
      countsText: "2 removed · 1 updated · 4 playlists re-exported",
    });
  });

  // Zero is dropped like every other count here, so a job that touched no
  // playlist reads the same as it did before re-export existed. This is the
  // opposite of the disk-sync PANEL, which spells its zeros out.
  it("drops the re-export count from done rows when no playlist changed", () => {
    reorganizeData = {
      ...idleReorganize, phase: "done", job_id: "r1", total: 8, processed: 8,
      moved: 8, playlists_reexported: 0,
    };
    diskSyncData = {
      ...idleDiskSync, phase: "done", job_id: "d1", total: 600, processed: 600,
      removed: 2, playlists_reexported: 0,
    };
    const { result } = renderActivity();
    const counts = result.current.activity.rows.map((r) => r.countsText);
    expect(counts).toEqual(["8 moved", "2 removed"]);
  });

  it("maps a stopped disk sync to a done row carrying the partial-progress count", () => {
    diskSyncData = {
      ...idleDiskSync, phase: "stopped", job_id: "d1", processed: 3, total: 10,
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "disk-sync:d1",
        kind: "disk-sync",
        label: "Disk sync",
        scope: "library",
        state: "done",
        countsText: "stopped early · 3 of 10 processed",
        href: "/settings/beets",
      },
    ]);
    expect(result.current.activity.runningCount).toBe(0);
  });

  it("puts failed rows first and keeps the source order within each group", () => {
    lyricsData = { ...idleLyrics, phase: "running", job_id: "L1" };
    artistArtData = { ...idleArtistArt, phase: "done", job_id: "a1" };
    reorganizeData = { ...idleReorganize, phase: "failed", job_id: "r1" };
    diskSyncData = { ...idleDiskSync, phase: "failed", job_id: "d1" };
    const { result } = renderActivity();
    expect(result.current.activity.rows.map((row) => row.id)).toEqual([
      "reorganize:r1",
      "disk-sync:d1",
      "lyrics:L1",
      "artist-art:a1",
    ]);
  });

  it("drops idle and stopped phases entirely", () => {
    lyricsData = { ...idleLyrics, phase: "stopped", job_id: "L1" };
    artistArtData = { ...idleArtistArt, phase: "stopped", job_id: "a1" };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([]);
  });

  it("carries the error on failed rows and removes them on dismiss, persisting to localStorage", () => {
    reorganizeData = {
      ...idleReorganize, phase: "failed", job_id: "r1", error: "library locked",
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([
      {
        id: "reorganize:r1",
        kind: "reorganize",
        label: "Reorganize",
        scope: "library",
        state: "failed",
        countsText: "library locked",
        href: "/settings/beets",
      },
    ]);

    act(() => result.current.dismissals.dismiss("reorganize:r1"));

    expect(result.current.activity.rows).toEqual([]);
    expect(storedDismissals()).toEqual(["reorganize:r1"]);
  });

  it("removes a done row on dismiss and leaves the other rows", () => {
    lyricsData = { ...idleLyrics, phase: "done", job_id: "L1", found: 5 };
    // A stopped disk sync is a "done" row too.
    diskSyncData = {
      ...idleDiskSync, phase: "stopped", job_id: "d1", processed: 3, total: 10,
    };
    const { result } = renderActivity();
    const ids = () => result.current.activity.rows.map((row) => row.id);
    expect(ids()).toEqual(["lyrics:L1", "disk-sync:d1"]);

    act(() => result.current.dismissals.dismiss("lyrics:L1"));
    expect(ids()).toEqual(["disk-sync:d1"]);

    act(() => result.current.dismissals.dismiss("disk-sync:d1"));
    expect(ids()).toEqual([]);
  });

  it("shows the next run of a kind whose last run was dismissed", () => {
    reorganizeData = {
      ...idleReorganize, phase: "done", job_id: "r1", moved: 8,
    };
    const { result, rerender } = renderActivity();
    act(() => result.current.dismissals.dismiss("reorganize:r1"));
    expect(result.current.activity.rows).toEqual([]);

    reorganizeData = {
      ...idleReorganize, phase: "done", job_id: "r2", moved: 1,
    };
    rerender();
    expect(result.current.activity.rows.map((row) => row.id)).toEqual([
      "reorganize:r2",
    ]);
  });

  it("drops a row another tab dismissed, without a reload", () => {
    lyricsData = { ...idleLyrics, phase: "done", job_id: "L1", found: 5 };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toHaveLength(1);

    act(() => {
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(["lyrics:L1"]));
      window.dispatchEvent(new StorageEvent("storage", { key: DISMISSED_KEY }));
    });

    expect(result.current.activity.rows).toEqual([]);
  });

  it("stops listening for other tabs' writes once unmounted", () => {
    const added = vi.spyOn(window, "addEventListener");
    const removed = vi.spyOn(window, "removeEventListener");
    const storageListeners = (spy: typeof added | typeof removed) =>
      spy.mock.calls.filter(([type]) => type === "storage").map(([, listener]) => listener);
    try {
      const { unmount } = renderActivity();
      expect(storageListeners(added)).not.toEqual([]);
      expect(storageListeners(removed)).toEqual([]);

      unmount();
      expect(storageListeners(removed)).toEqual(storageListeners(added));
    } finally {
      added.mockRestore();
      removed.mockRestore();
    }
  });

  it("keeps another tab's dismissal when this tab dismisses its own row", () => {
    const { result } = renderActivity();
    // No storage event: the write must re-read storage, not trust its cache.
    localStorage.setItem(DISMISSED_KEY, JSON.stringify(["lyrics:L1"]));

    act(() => result.current.dismissals.dismiss("reorganize:r1"));

    expect(storedDismissals()).toEqual(["lyrics:L1", "reorganize:r1"]);
  });

  it.each([
    ["broken JSON", "{not json"],
    ["a non-array", '{"lyrics:L1":true}'],
    ["null", "null"],
    ["an array of non-strings", '[1,null,["lyrics:L1"]]'],
  ])("reads %s in storage as nothing dismissed", (_, stored) => {
    localStorage.setItem(DISMISSED_KEY, stored);
    lyricsData = { ...idleLyrics, phase: "done", job_id: "L1", found: 5 };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toHaveLength(1);
    expect(result.current.dismissals.dismissed.size).toBe(0);
  });

  // The two storage failures are different: a browser that blocks site data
  // throws on the `localStorage` property itself, a full store only on write.
  // Either way the dismissal still holds until the page reloads. (The module
  // keeps it in memory, so these two use job ids no other test uses.)
  it.each<[string, string, PropertyDescriptor]>([
    [
      "blocked",
      "blocked-1",
      {
        get() {
          throw new DOMException("The operation is insecure.", "SecurityError");
        },
      },
    ],
    [
      "full",
      "full-1",
      {
        value: {
          getItem: () => null,
          setItem: () => {
            throw new DOMException("Quota exceeded.", "QuotaExceededError");
          },
        },
      },
    ],
  ])("still dismisses a row while storage is %s", (_, jobId, descriptor) => {
    lyricsData = { ...idleLyrics, phase: "done", job_id: jobId, found: 5 };
    withLocalStorage(descriptor, () => {
      const { result, rerender, unmount } = renderActivity();
      expect(result.current.activity.rows).toHaveLength(1);

      act(() => result.current.dismissals.dismiss(`lyrics:${jobId}`));
      rerender();

      expect(result.current.activity.rows).toEqual([]);
      unmount();
    });
  });

  it.each(["failed", "done"] as const)("excludes a %s row whose id was dismissed in an earlier mount (localStorage round-trip)", (phase) => {
    localStorage.setItem(DISMISSED_KEY, JSON.stringify(["artist-art:a1"]));
    artistArtData = { ...idleArtistArt, phase, job_id: "a1" };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toEqual([]);
    expect(result.current.dismissals.dismissed.has("artist-art:a1")).toBe(true);
  });

  it("never filters running rows by dismissal — only finished ones", () => {
    localStorage.setItem(DISMISSED_KEY, JSON.stringify(["artist-art:a1"]));
    artistArtData = {
      ...idleArtistArt, phase: "running", job_id: "a1",
      processed: 1, total: 4,
    };
    const { result } = renderActivity();
    expect(result.current.activity.rows).toHaveLength(1);
    expect(result.current.activity.runningCount).toBe(1);
  });
});
