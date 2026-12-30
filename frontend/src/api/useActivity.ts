// frontend/src/api/useActivity.ts
//
// The activity read model (spec §2): ONE composition hook over the five
// existing polling hooks — no new polling, no backend change. Cadences stay
// owned by the source hooks (import/acquisition 5s↔30s adaptive; lyrics,
// artist-art and reorganize poll at 1s only while running). Terminal rows
// exist only while the underlying hook still reports a terminal phase — no
// synthetic history. Dismissed row ids live in localStorage
// ("md.activity.dismissed"), so a dismissal lasts per browser, behind a
// module-level useSyncExternalStore store, so the popover's dismiss() and
// every useActivity() stay in lockstep without a context provider.
import { useSyncExternalStore } from "react";

import { useAcquisitionStatus } from "@/api/useAcquisitionStatus";
import { useActiveImport } from "@/api/useActiveImport";
import { useArtistArtBackfillStatus } from "@/api/useArtistArt";
import { useDiskSyncStatus } from "@/api/useDiskSync";
import { useLyricsBackfillStatus } from "@/api/useLyricsBackfill";
import { useReorganizeStatus } from "@/api/useReorganize";
import { plural } from "@/lib/format";
import type { AcquisitionQueueStatus } from "@/api/useAcquisitionStatus";
import type { ActiveImportStatus } from "@/api/useActiveImport";
import type { ArtistArtBackfillStatus } from "@/api/useArtistArt";
import type { DiskSyncStatus } from "@/api/useDiskSync";
import type { LyricsBackfillStatus } from "@/api/useLyricsBackfill";
import type { ReorganizeBackfillStatus } from "@/api/useReorganize";

export type ActivityRow = {
  id: string;
  kind:
    | "import"
    | "lyrics"
    | "artist-art"
    | "reorganize"
    | "disk-sync"
    | "acquisition";
  label: string;
  scope?: string;
  state: "running" | "failed" | "done";
  progress?: { done: number; total: number };
  countsText?: string;
  href?: string;
};

// ---------------------------------------------------------------------------
// Dismissals — localStorage-backed external store.

const DISMISSED_KEY = "md.activity.dismissed";

const listeners = new Set<() => void>();

// Snapshot cache keyed on the raw storage string: useSyncExternalStore needs
// a STABLE reference between writes (a fresh Set per getSnapshot call would
// re-render forever). `undefined` sentinel ≠ null so the first read parses.
let lastRaw: string | null | undefined;
let lastSet: Set<string> = new Set();

function readDismissed(): Set<string> {
  let raw: string | null;
  try {
    raw = localStorage.getItem(DISMISSED_KEY);
  } catch {
    raw = null; // storage blocked
  }
  if (raw === lastRaw) {
    return lastSet;
  }
  lastRaw = raw;
  try {
    const parsed: unknown = raw === null ? [] : JSON.parse(raw);
    lastSet = new Set(
      Array.isArray(parsed)
        ? parsed.filter((entry): entry is string => typeof entry === "string")
        : [],
    );
  } catch {
    // Corrupt storage (hand-edited devtools, etc.) reads as "nothing
    // dismissed" — finished rows reappear, which is the safe direction.
    lastSet = new Set();
  }
  return lastSet;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Another tab's write. The browser never sends this event to the tab that
  // wrote, so dismiss() still notifies `listeners` itself.
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function dismiss(id: string): void {
  const next = new Set(readDismissed());
  next.add(id);
  try {
    localStorage.setItem(DISMISSED_KEY, JSON.stringify([...next]));
  } catch {
    // Storage blocked or full: the dismissal lasts until this page reloads.
  }
  // After a refused write the raw string is still `lastRaw`, so
  // readDismissed() keeps returning this set. After a good one it re-parses.
  lastSet = next;
  for (const listener of listeners) {
    listener();
  }
}

/** Dismissed row ids (per browser). All call sites share one
 * store, so a dismiss in the popover immediately drops the row from every
 * `useActivity()` consumer. */
export function useActivityDismissals(): {
  dismissed: Set<string>;
  dismiss: (id: string) => void;
} {
  const dismissed = useSyncExternalStore(subscribe, readDismissed);
  return { dismissed, dismiss };
}

// ---------------------------------------------------------------------------
// Per-source row builders. Each returns null when the source has nothing to
// show ("idle"/"stopped" phases — a user-initiated stop is not an outcome,
// matching the old banners' posture).

/** "5 found · 2 skipped" — zero segments dropped; all-zero → undefined. */
function outcomeCounts(
  parts: ReadonlyArray<readonly [number, string]>,
): string | undefined {
  const text = parts
    .filter(([n]) => n > 0)
    .map(([n, word]) => `${n} ${word}`)
    .join(" · ");
  return text === "" ? undefined : text;
}

function importRow(status: ActiveImportStatus | undefined): ActivityRow | null {
  if (!status?.active) {
    return null;
  }
  // An inbox-origin import is already represented by the acquisition row
  // ("Importing from slskd") — rendering both would double-count one job.
  if (status.origin === "inbox") {
    return null;
  }
  if (status.origin === "sweep") {
    // The sweep's whole point is bulk: surface its counters, not the generic
    // import label. The row stays "running" (the probe has no terminal phase)
    // and vanishes when the sweep ends — same posture as the manual row.
    return {
      id: `import:${status.job_id ?? "active"}`,
      kind: "import",
      label: "Sweep & bank",
      scope: status.sweep?.current_folder ?? undefined,
      state: "running",
      countsText: status.sweep
        ? `${status.sweep.processed} processed · ${status.sweep.banked} banked`
        : undefined,
      href: status.job_id != null ? `/import?job=${status.job_id}` : "/import",
    };
  }
  // NOTE: the probe has NO terminal phase (active just flips false), so the
  // import row is always "running" and simply disappears when the job ends.
  return {
    id: `import:${status.job_id ?? "active"}`,
    kind: "import",
    label: "Import",
    state: "running",
    countsText:
      status.needs_review_count > 0
        ? `${status.needs_review_count} awaiting review`
        : undefined,
    href:
      status.job_id != null ? `/import?job=${status.job_id}` : "/import",
  };
}

function acquisitionRow(
  status: AcquisitionQueueStatus | undefined,
): ActivityRow | null {
  // The phase enum is only "idle" | "running" — the durable set-aside/failed
  // totals are the Review page's surface, not activity rows.
  if (status?.phase !== "running") {
    return null;
  }
  return {
    id: "acquisition:queue",
    kind: "acquisition",
    label: "Importing from slskd",
    scope: status.current ?? undefined,
    state: "running",
    countsText: status.queued > 0 ? `${status.queued} queued` : undefined,
    href: "/review",
  };
}

function lyricsRow(
  status: LyricsBackfillStatus | undefined,
): ActivityRow | null {
  if (status === undefined) {
    return null;
  }
  const id = `lyrics:${status.job_id ?? "job"}`;
  const label = status.album_id != null ? "Fetching lyrics" : "Lyrics backfill";
  const href =
    status.album_id != null
      ? `/albums/${status.album_id}`
      : "/settings/metadata";
  if (status.phase === "running") {
    return {
      id, kind: "lyrics", label, scope: status.scope_label, state: "running",
      progress: { done: status.processed, total: status.total },
      href,
    };
  }
  if (status.phase === "failed") {
    return {
      id, kind: "lyrics", label, scope: status.scope_label, state: "failed",
      countsText: status.error ?? undefined,
      href,
    };
  }
  if (status.phase === "done") {
    return {
      id, kind: "lyrics", label, scope: status.scope_label, state: "done",
      countsText: outcomeCounts([
        [status.found, "found"],
        [status.instrumental, "instrumental"],
        [status.not_found, "not found"],
        [status.skipped, "skipped"],
        [status.failed, "failed"],
      ]),
      href,
    };
  }
  return null;
}

function artistArtRow(
  status: ArtistArtBackfillStatus | undefined,
): ActivityRow | null {
  if (status === undefined) {
    return null;
  }
  const id = `artist-art:${status.job_id ?? "job"}`;
  if (status.phase === "running") {
    return {
      id, kind: "artist-art", label: "Writing artist art",
      scope: status.scope_label, state: "running",
      progress: { done: status.processed, total: status.total },
      href: "/settings/metadata",
    };
  }
  if (status.phase === "failed") {
    return {
      id, kind: "artist-art", label: "Writing artist art",
      scope: status.scope_label, state: "failed",
      countsText: status.error ?? undefined,
      href: "/settings/metadata",
    };
  }
  if (status.phase === "done") {
    return {
      id, kind: "artist-art", label: "Writing artist art",
      scope: status.scope_label, state: "done",
      countsText: outcomeCounts([
        [status.written, "written"],
        [status.skipped, "skipped"],
        [status.failed, "failed"],
      ]),
      href: "/settings/metadata",
    };
  }
  return null;
}

function reorganizeRow(
  status: ReorganizeBackfillStatus | undefined,
): ActivityRow | null {
  if (status === undefined) {
    return null;
  }
  const id = `reorganize:${status.job_id ?? "job"}`;
  if (status.phase === "running") {
    return {
      id, kind: "reorganize", label: "Reorganize",
      scope: status.scope_label, state: "running",
      progress: { done: status.processed, total: status.total },
      href: "/settings/beets",
    };
  }
  if (status.phase === "failed") {
    return {
      id, kind: "reorganize", label: "Reorganize",
      scope: status.scope_label, state: "failed",
      countsText: status.error ?? undefined,
      href: "/settings/beets",
    };
  }
  if (status.phase === "done") {
    return {
      id, kind: "reorganize", label: "Reorganize",
      scope: status.scope_label, state: "done",
      countsText: outcomeCounts([
        [status.moved, "moved"],
        [status.skipped, "skipped"],
        [status.failed, "failed"],
        [status.orphans_trashed, "cleaned up"],
        [
          status.playlists_reexported,
          `${plural(status.playlists_reexported, "playlist")} re-exported`,
        ],
      ]),
      href: "/settings/beets",
    };
  }
  return null;
}

function diskSyncRow(status: DiskSyncStatus | undefined): ActivityRow | null {
  if (status === undefined) {
    return null;
  }
  const id = `disk-sync:${status.job_id ?? "job"}`;
  if (status.phase === "running") {
    return {
      id, kind: "disk-sync", label: "Disk sync", scope: "library",
      state: "running",
      progress: { done: status.processed, total: status.total },
      href: "/settings/beets",
    };
  }
  if (status.phase === "failed") {
    return {
      id, kind: "disk-sync", label: "Disk sync", scope: "library",
      state: "failed",
      countsText: status.error ?? undefined,
      href: "/settings/beets",
    };
  }
  if (status.phase === "stopped") {
    return {
      id, kind: "disk-sync", label: "Disk sync", scope: "library",
      state: "done",
      countsText: `stopped early · ${status.processed} of ${status.total} processed`,
      href: "/settings/beets",
    };
  }
  if (status.phase === "done") {
    return {
      id, kind: "disk-sync", label: "Disk sync", scope: "library",
      state: "done",
      countsText: outcomeCounts([
        [status.removed, "removed"],
        [status.updated, "updated"],
        [status.emptied_albums, `${plural(status.emptied_albums, "album")} pruned`],
        [status.read_errors, plural(status.read_errors, "read error")],
        [
          status.playlists_reexported,
          `${plural(status.playlists_reexported, "playlist")} re-exported`,
        ],
      ]),
      href: "/settings/beets",
    };
  }
  return null;
}

// ---------------------------------------------------------------------------

/** Every activity row, dismissed or not — what the toast effect diffs. It must
 * not see dismissals: a job can be dismissed in another tab before this tab's
 * poll sees it finish, and a filtered row would vanish without its toast. */
export function useActivityRows(): ActivityRow[] {
  const importStatus = useActiveImport().data;
  const acquisitionStatus = useAcquisitionStatus().data;
  const lyricsStatus = useLyricsBackfillStatus().data;
  const artistArtStatus = useArtistArtBackfillStatus().data;
  const reorganizeStatus = useReorganizeStatus().data;
  const diskSyncStatus = useDiskSyncStatus().data;

  return [
    importRow(importStatus),
    acquisitionRow(acquisitionStatus),
    lyricsRow(lyricsStatus),
    artistArtRow(artistArtStatus),
    reorganizeRow(reorganizeStatus),
    diskSyncRow(diskSyncStatus),
  ].filter((row): row is ActivityRow => row !== null);
}

/** The activity rows a person sees, failed ones first. Finished (done or
 * failed) rows go once dismissed, running rows never do. Ids are job-scoped, so
 * a new run has a new id and shows again; a finished job that changes state
 * under the SAME id stays hidden. */
export function useActivity(): { rows: ActivityRow[]; runningCount: number } {
  const { dismissed } = useActivityDismissals();
  const visible = useActivityRows().filter(
    (row) => row.state === "running" || !dismissed.has(row.id),
  );
  const rows = [
    ...visible.filter((row) => row.state === "failed"),
    ...visible.filter((row) => row.state !== "failed"),
  ];

  return {
    rows,
    runningCount: rows.filter((row) => row.state === "running").length,
  };
}
