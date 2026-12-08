import {
  Fragment,
  memo,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, useNavigate, useParams } from "react-router";
import { toast } from "sonner";

import {
  type PlaylistDetail,
  type PlaylistMergeResult,
  type PlaylistTrack,
  useDeletePlaylist,
  useDeletePlaylistArtwork,
  usePlaylist,
  useRemoveEntry,
  useRenamePlaylist,
  useReorderTracks,
  useResolveEntry,
  useSetTargets,
  useSyncPlaylist,
  useUploadPlaylistArtwork,
} from "@/api/usePlaylists";
import { type PlexUserList, usePlexUsers } from "@/api/usePlex";
import { BackLink } from "@/components/albums/album-grid";
import { MergePlaylistDialog } from "@/components/playlists/MergePlaylistDialog";
import { PlaylistCover } from "@/components/playlists/PlaylistCover";
import {
  type SyncStatus,
  StatusLine,
  playlistSyncStatus,
  syncStatus,
} from "@/components/playlists/plexSyncStatus";
import { TrackMatchPicker } from "@/components/playlists/TrackMatchPicker";
import {
  Close,
  Cover,
  Edit,
  Error as ErrorIcon,
  Merge,
  MoveDown,
  MoveUp,
  MusicFallback,
  Remove,
  Refresh,
  Spinner,
  Success,
  Upload,
  Warning,
} from "@/components/icons";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { StatusBanner } from "@/components/system/StatusBanner";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDuration, plural, SEGMENT_SEP } from "@/lib/format";
import { useDeferredH1Focus } from "@/lib/useDeferredH1Focus";
import { useFocusAfterMutation } from "@/lib/useFocusAfterMutation";
import { cn } from "@/lib/utils";

/** What the row shows (and what we announce): a vanished beets item keeps its
 * slot but reads as "(removed track)" when it has no title. */
function displayTitle(track: PlaylistTrack): string {
  return track.available ? track.title : track.title || "(removed track)";
}

type PlexTargetState = PlaylistDetail["plex"][string];

/** Why Plex couldn't place one track on the last sync. */
type PlexMissReason = PlexTargetState["missing_tracks"][number]["reason"];

/** The reasons the shared row badge shows, read off ONE account's list. The
 * matcher's three (`not_found`, `ambiguous`, `claimed_by_other_track`) come
 * from the one library resolve, so every account that synced carries them
 * alike. `duplicate_collapsed` mostly does too, but not on a restricted
 * account: a repeat its share hides is two `not_shared` rows there and one
 * `duplicate_collapsed` on the admin, so which account is read decides whether
 * that badge shows. `not_shared` is per ACCOUNT (the admin never has it; two
 * accounts can differ), so it never enters the shared badge — it has its own
 * chip, built across the checked accounts by `notSharedByItem`. Narrowing the
 * type here is what keeps `MISS_TITLES`/`MISS_BADGES` from carrying copy that
 * can never show. */
type SharedMissReason = Exclude<PlexMissReason, "not_shared">;

function isSharedMiss(reason: PlexMissReason): reason is SharedMissReason {
  return reason !== "not_shared";
}

/** The tooltip for each miss reason — they're different remedies (nothing
 * matched at all vs. several matched and we refuse to guess vs. every match
 * already spoken for by another track here vs. a repeat the Plex copy holds
 * once), so each row says which one it hit rather than a generic "not found".
 *
 * The third is why this list grew: a claimed-away candidate used to report
 * `not_found`, whose remedy sends the user to check their Plex library for a
 * file that is not the problem — the pool was not empty, it was taken.
 *
 * `duplicate_collapsed` says only what happened, never why: the server answers
 * 200 whether it refused the second row or silently swallowed it, so no client
 * can tell those apart and neither may be named. What it CAN state is the
 * outcome (this playlist lists the track more than once; the Plex copy keeps
 * one row) and the one thing that changes it — which is not a re-sync, so that
 * entry ends on the remedy that actually works. */
const MISS_TITLES: Record<SharedMissReason, string> = {
  not_found:
    "Plex has no track with this file, and nothing matched by its tags. Check the file is in your Plex library, then sync again.",
  ambiguous:
    "Several Plex tracks matched this track's tags, and none has its file, so MusicDrop won't guess which one. Sort out the copies in Plex, then sync again.",
  claimed_by_other_track:
    "Every Plex track matching this track's tags was already matched to a different track in this playlist, and reusing one would put the same recording in twice. Add this track's own file to your Plex library, then sync again.",
  duplicate_collapsed:
    "This playlist lists this track more than once, and the Plex copy keeps a single row for it. MusicDrop can't make Plex hold a second row; remove the repeat from this playlist to stop it being reported.",
};

/** The row badge for each miss reason: the words a sighted user reads on the
 * chip AND the phrase assistive tech is handed (the sr-only carrier below).
 *
 * Three of the four are absences and share one label — including
 * `claimed_by_other_track`, where a LOOKALIKE is on Plex but THIS track still
 * is not, so the badge stays true and only the tooltip has to explain why. The
 * fourth is NOT an absence: that track is on Plex and playable, so labelling it
 * "Not in Plex" would be a plain falsehood on a row the user can play — and a
 * badge caught lying once is a badge nobody reads on the rows where it is
 * true.
 *
 * The label speaks about the TRACK, not the row, because both rows of a doubled
 * item are marked (the misses are keyed by library item) — including the one
 * whose copy is the row Plex kept. "In Plex once" is the state of the track,
 * so it reads correctly on either. */
const MISS_BADGES: Record<SharedMissReason, string> = {
  not_found: "Not in Plex",
  ambiguous: "Not in Plex",
  claimed_by_other_track: "Not in Plex",
  duplicate_collapsed: "In Plex once",
};

/** True when a shared account's last sync saw the WHOLE playlist, so its miss
 * list is the one the owner's would be: the list is complete (not cut at the
 * server's cap) and holds no `not_shared` row.
 *
 * Read off the record rather than the share's labels in `/api/plex/users`: it
 * needs no second request to have loaded, and it is exact for THIS playlist —
 * a filtered share that happens to let every track here through is as good a
 * source as an unfiltered one, while an empty label list does not prove that
 * nothing else in the share hides a track. */
function seesWholePlaylist(state: PlexTargetState): boolean {
  const misses = state.missing_tracks;
  return misses.length >= state.missing && !misses.some((miss) => miss.reason === "not_shared");
}

/** The recorded target whose copy of the shared resolution is trustworthy: the
 * first one carrying a non-zero tally. Accounts the record still ticks come
 * before accounts it no longer ticks, and within each group: the owner (named
 * explicitly, because a numeric Plex user id sorts ahead of "admin" in a JS
 * object), then any account that saw the whole playlist, then the rest. One
 * library scan serves every target, so every target that went through carries
 * identical numbers and the same matcher misses; a FAILED target stores zeros
 * and an empty miss list, which must never overwrite the signal a succeeding
 * target recorded —
 * with one exception the backend makes deliberately: a SMART-playlist failure
 * is reported failed while the resolution itself SUCCEEDED (Plex just refuses
 * to apply it to a smart playlist), so that target keeps the real tally and
 * misses instead of zeros — zeroing would say "nothing matched", a different
 * diagnosis from the playlist being smart.
 *
 * Both orderings are for the row badges. A restricted account's list holds a
 * repeat its share hides as two `not_shared` rows rather than one
 * `duplicate_collapsed`, so the badges are read off an account that saw
 * everything whenever one exists. And an unticked account's entry outlives its
 * copy when the removal is not confirmed: the server keeps it, tally and all,
 * with an EMPTY miss list (owner included), which would read as "nothing
 * missed" and wipe every badge, so it ranks after every ticked account.
 * Null when nothing carries a tally: every target failed, or the record
 * predates the tally entirely. */
function resolvedTargetState(playlist: PlaylistDetail) {
  const entries = Object.entries(playlist.plex ?? {});
  const ticked = (key: string) =>
    key === "admin" ? playlist.sync_to_owner : playlist.target_plex_users.includes(key);
  const rank = ([key, state]: [string, PlexTargetState]) => {
    let within = 2;
    if (key === "admin") {
      within = 0;
    } else if (seesWholePlaylist(state)) {
      within = 1;
    }
    return (ticked(key) ? 0 : 3) + within;
  };
  // The sort is stable, so accounts of one rank keep their record order.
  const ordered = [...entries].sort((a, b) => rank(a) - rank(b));
  for (const [, state] of ordered) {
    const counts = state.matched_by;
    if (counts && counts.path + counts.artist_title + counts.album_length > 0) {
      return state;
    }
  }
  // Nothing carries a NON-ZERO tally. Usually that is genuinely no news — a
  // failed push zeroes the tally, and a pre-tally record has none at all — but
  // there is one case where the zeros ARE the result: `empty` means the resolve
  // ran and matched nothing. For a whole playlist that is a wrong
  // `library_path`, the loudest diagnosis this surface has. Treating it as no
  // news is what kept the worst case invisible while a PARTIAL miss warned.
  // Both other silences survive because this pass demands a tally that EXISTS
  // (a pre-tally record has none) and a status that is not `failed`.
  for (const [, state] of ordered) {
    if (state.matched_by && state.status === "empty") {
      return state;
    }
  }
  return null;
}

/** item id -> why Plex couldn't place it on the last sync. Keyed by item id (not
 * row uid) because the resolve is per library track: two rows for one item are
 * both missing or both found. Any target that went through carries THE list —
 * one resolve against the (server-global) ratingKeys serves every fan-out
 * target — and a FAILED target stores an empty one, so the list is read off
 * `resolvedTargetState`, never off admin alone.
 *
 * `not_shared` is skipped: it is the one reason that is NOT the same for every
 * account, so when the admin failed and a share-restricted account's list is
 * the one read, its hidden tracks must not turn into a global badge. */
function plexMissesByItem(playlist: PlaylistDetail): Map<number, SharedMissReason> {
  // A record from before the tally existed carries misses but no counts, so it
  // cannot satisfy resolvedTargetState — fall back to admin's list for those,
  // which is exactly what this function always read.
  const source = resolvedTargetState(playlist) ?? playlist.plex?.admin;
  const out = new Map<number, SharedMissReason>();
  for (const miss of source?.missing_tracks ?? []) {
    if (isSharedMiss(miss.reason)) {
      out.set(miss.item_id, miss.reason);
    }
  }
  return out;
}

/** One Plex account as `/api/plex/users` lists it. */
type PlexUser = PlexUserList["users"][number];

/** The chip a row wears when a checked account's Plex share hides its track:
 * the visible words, the sentence the chip is described by (and its popover
 * shows when no share filter is known), and — when every account is named and
 * at least one share's filter is known — the accounts with their filters, for
 * the popover to say WHY. `key` is the whole content as one string, so the
 * memoized row can compare chips by what they say rather than by identity. */
interface NotSharedChip {
  label: string;
  title: string;
  accounts: ReadonlyArray<Pick<PlexUser, "id" | "name" | "labels" | "excluded_labels">> | null;
  key: string;
}

const nameList = new Intl.ListFormat("en", { type: "conjunction" });

/** What lets the track through, lightest first: a label on the album (what
 * fixed the live install's label-filtered account), or a change to the
 * share(s). */
function shareRemedy(count: number): string {
  return `Change the album's labels or the ${plural(count, "share")} in Plex.`;
}

/** The chip for one track hidden from `users.length` accounts. A user is null
 * when the Plex user list has not loaded, failed, or no longer lists that
 * account: the chip then counts accounts instead, because a raw Plex user id
 * is not a name anyone knows, and the fact itself must not wait on the list. */
function notSharedChip(users: ReadonlyArray<PlexUser | null>): NotSharedChip {
  const count = users.length;
  const known = users.filter((user): user is PlexUser => user !== null);
  const allNamed = known.length === count;
  const names = known.map((user) => user.name);
  const label =
    count === 1 && allNamed
      ? `Not shared with ${names[0]}`
      : `Not shared with ${count} ${plural(count, "account")}`;
  let title: string;
  if (count === 1) {
    const whose = allNamed ? `${names[0]}'s` : "An account's";
    title = `${whose} Plex share hides this track's album. ${shareRemedy(count)}`;
  } else {
    const whom = allNamed ? nameList.format(names) : `${count} accounts`;
    title = `The Plex shares for ${whom} hide this track's album. ${shareRemedy(count)}`;
  }
  const filtered = known.some(
    (user) => user.labels.length > 0 || user.excluded_labels.length > 0,
  );
  const accounts =
    allNamed && filtered
      ? known.map(({ id, name, labels, excluded_labels }) => ({
          id,
          name,
          labels,
          excluded_labels,
        }))
      : null;
  return { label, title, accounts, key: JSON.stringify([label, title, accounts]) };
}

/** item id -> the sharing chip, across every CHECKED account whose last sync
 * reported the track `not_shared`. Kept apart from `plexMissesByItem` because
 * it is a different fact: that one is the library's, this one each account's.
 *
 * "Checked" is the page's optimistic target set, the same one that decides
 * whether an account's status line shows, so unticking an account drops its
 * chips with its status. A failed account is skipped: its copy is not what
 * this sync made, and the one failed state that keeps its misses (a smart
 * playlist) says so on its own status line. The admin needs no skip: the
 * checked set holds Plex user ids only, and the admin never carries a
 * `not_shared` miss. */
function notSharedByItem(
  playlist: PlaylistDetail,
  checked: ReadonlySet<string>,
  users: ReadonlyMap<string, PlexUser>,
): Map<number, NotSharedChip> {
  const accounts = new Map<number, Set<string>>();
  for (const [key, state] of Object.entries(playlist.plex ?? {})) {
    if (!checked.has(key) || state.status === "failed") {
      continue;
    }
    for (const miss of state.missing_tracks) {
      if (miss.reason === "not_shared") {
        const seen = accounts.get(miss.item_id) ?? new Set<string>();
        seen.add(key);
        accounts.set(miss.item_id, seen);
      }
    }
  }
  const out = new Map<number, NotSharedChip>();
  for (const [itemId, keys] of accounts) {
    out.set(itemId, notSharedChip([...keys].map((key) => users.get(key) ?? null)));
  }
  return out;
}

/** How the last sync FOUND each track it placed on Plex, in the three ways the
 * server tallies (`PlexMatchCounts`). Split out of the wire shape so the copy
 * below reads one flat object and never has to know the field names.
 *
 * `total` is the number of tracks the sync actually resolved — always the sum,
 * never the playlist length, so the sentence built from it stays true when some
 * rows are missing from Plex (those are the separate "N not in Plex" count). */
interface MatchBreakdown {
  total: number;
  path: number;
  artistTitle: number;
  albumLength: number;
}

/** THE tally for the last sync, or null when there is nothing to say.
 *
 * ONE tally per sync, not one per target: the server resolves the library once
 * and reuses that resolution for every account (`sync_playlist_to_targets`
 * scans before the per-target loop; ratingKeys are server-global), so every
 * target it reached carries the SAME numbers and repeating them under each
 * fan-out user would imply each account was looked up separately.
 *
 * Which target we read them off is therefore free — so we read the first that
 * HAS any, admin first. A target whose push failed records zeros even when the
 * resolution behind it succeeded — except a SMART-playlist failure, where the
 * resolution did succeed, Plex just refused to apply it to a smart playlist,
 * and that target keeps the real tally and misses instead of zeros — so
 * reading admin alone would throw the whole summary away (the "nothing matched
 * by file" warning included) whenever the owner's own push is the one that
 * failed and a fan-out target went through.
 *
 * All-zero EVERYWHERE means "nothing to say", NEVER "zero matched by file": a
 * record written before the server started tallying has no counts, and a sync
 * where every target failed zeroes them all. Reading zero as evidence would
 * invent the exact false alarm this surface exists to avoid — so an empty sum
 * is skipped, and nothing but empty sums returns null and renders nothing. */
function matchBreakdown(playlist: PlaylistDetail): MatchBreakdown | null {
  const counts = resolvedTargetState(playlist)?.matched_by;
  if (!counts) {
    return null;
  }
  return {
    total: counts.path + counts.artist_title + counts.album_length,
    path: counts.path,
    artistTitle: counts.artist_title,
    albumLength: counts.album_length,
  };
}

/** True when at least one track was found by something weaker than its file —
 * the only condition under which this surface says anything beyond the count. */
function hasWeakMatches(breakdown: MatchBreakdown): boolean {
  return breakdown.path < breakdown.total;
}

/** The counts, as one sentence a Plex user can read without knowing how
 * MusicDrop matches. "by file" is the strong rung; the other two are named for
 * what they compared, not for their internal names.
 *
 * It leads with "Last sync" because the words describe the LAST sync's
 * evidence, not a live state: fixing the cause doesn't clear a stale sentence,
 * and reading it as "now" would make a setup the user just fixed still read as
 * broken until the next sync re-tests it.
 *
 * A zero file count is stated OUT LOUD ("none by file") rather than dropped
 * from the list: the absence of that clause is precisely what went unnoticed
 * for years, and a reader cannot notice a clause that was never printed. */
function matchCountsSentence(breakdown: MatchBreakdown): string {
  const tracks = `${breakdown.total} ${breakdown.total === 1 ? "track" : "tracks"}`;
  const weaker: string[] = [];
  if (breakdown.artistTitle > 0) {
    weaker.push(`${breakdown.artistTitle} by artist and title`);
  }
  if (breakdown.albumLength > 0) {
    weaker.push(`${breakdown.albumLength} by album, title and length`);
  }
  if (breakdown.total === 0) {
    // NEVER "matched 0 tracks by file": every rung missed, so naming the file
    // rung would report the strongest evidence as the one that was tried and
    // failed, when in fact none of the three found anything. "no tracks" also
    // keeps the `Last sync matched \d` negative pins meaningful for the
    // silences above.
    return "Last sync matched no tracks.";
  }
  if (weaker.length === 0) {
    return `Last sync matched ${tracks} by file.`;
  }
  // Semicolons between clauses, not commas: the album rung's name carries its
  // own comma, and "22 by artist and title, 6 by album, title and length" reads
  // (and is read ALOUD) as four buckets. Same joiner plexSyncStatus uses.
  const byFile = breakdown.path === 0 ? "none by file" : `${breakdown.path} by file`;
  return `Last sync matched ${tracks}: ${byFile}; ${weaker.join("; ")}.`;
}

/** What a weaker match risks, in the user's terms: a tag match can land on a
 * different copy of the track than the file they meant. */
const WEAK_MATCH_NOTE =
  "The rest were matched on their tags rather than their files, which can land on a different copy of a track.";

/** The announcement appended to the post-sync live-region message — "" on a
 * healthy sync, so the common case stays exactly as quiet as it was.
 *
 * Deliberately terser than the visible copy: a live region is read aloud in one
 * go, so it flags the problem and names where to fix it instead of reciting the
 * whole explanation the section already shows on screen. */
function matchAnnouncement(breakdown: MatchBreakdown | null): string {
  if (breakdown === null) {
    return "";
  }
  // `hasWeakMatches` is `path < total`, which is FALSE when everything is zero
  // — so gating on it alone silenced the one outcome most worth announcing.
  if (breakdown.total === 0) {
    return "Last sync matched no tracks — check the Plex library path in Settings.";
  }
  if (!hasWeakMatches(breakdown)) {
    return "";
  }
  const counts = matchCountsSentence(breakdown);
  return breakdown.path === 0
    ? `${counts} Nothing matched by file — check the Plex library path in Settings.`
    : `${counts} ${WEAK_MATCH_NOTE}`;
}

/** How the last sync found its tracks — the footnote of the Plex sync section.
 *
 * Three tiers, and the tiering is the whole design:
 *  - nothing recorded anywhere (a record predating the tally, or a sync whose
 *    every target failed) — renders nothing at all;
 *  - everything found by file, the normal case — one muted line, no icon, no
 *    color, at the section's footnote size. Present so the user has a baseline
 *    to notice a change AGAINST, quiet enough not to read as news;
 *  - not one track found by file — a warning box naming the likely cause. That
 *    is the failure this whole surface exists for: it means every path lookup
 *    missed, which for a whole playlist is a wrong `library_path`, not luck.
 *    A partial (some by file, some by tags) stays in the muted tier: a handful
 *    of tracks Plex holds under a different copy is ordinary, so escalating it
 *    would train the user to ignore the box that matters. */
/** The inline-warning shell both library-path wordings share, so the two can
 * never drift apart in appearance — only in the sentence they carry. */
function PathWarning({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <p className="border-warning/50 bg-warning/10 text-foreground flex items-start gap-2 rounded-md border p-2">
      <Warning className="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

function MatchSummary({ playlist }: Readonly<{ playlist: PlaylistDetail }>) {
  const breakdown = matchBreakdown(playlist);
  if (breakdown === null) {
    return null;
  }
  return (
    <div className="flex flex-col gap-1 text-xs">
      <p className="text-muted-foreground">{matchCountsSentence(breakdown)}</p>
      {breakdown.path === 0 ? (
        // The settings panel's inline-warning idiom: the icon is decoration,
        // the sentence carries the meaning, so nothing here is color-only.
        //
        // Two wordings, because the two cases are different news. When the tags
        // DID find tracks, the fallback is the risk worth naming. When nothing
        // matched at all, saying MusicDrop "fell back to matching on tags"
        // would describe a rescue that did not happen — and that is the case
        // where the path is most certainly wrong, so the copy must not soften.
        <PathWarning>
          {breakdown.total === 0 ? (
            <>
              Nothing matched at all — not by file, and not by tags. That almost always
              means the Plex library path in{" "}
              <Link to="/settings/integrations" className="focus-ring rounded-sm underline">
                Settings
              </Link>{" "}
              doesn’t point where Plex keeps your music, so no lookup could find anything.
              Fix the path in Settings, then sync again to re-test.
            </>
          ) : (
            <>
              Nothing matched by file. That usually means the Plex library path in{" "}
              <Link to="/settings/integrations" className="focus-ring rounded-sm underline">
                Settings
              </Link>{" "}
              doesn’t point where Plex keeps your music, so MusicDrop fell back to matching
              on tags — which can land on a different copy of a track. Fix the path in
              Settings, then sync again to re-test.
            </>
          )}
        </PathWarning>
      ) : (
        hasWeakMatches(breakdown) && <p className="text-muted-foreground">{WEAK_MATCH_NOTE}</p>
      )}
    </div>
  );
}

/** A first-time sync fails with a 409 when Plex isn't connected yet (no base
 * URL / token). `useSyncPlaylist` tags the thrown error with the HTTP status so
 * we can point the user at Settings instead of showing the generic retry copy. */
function isPlexNotConfigured(err: unknown): boolean {
  return err instanceof Error && (err as { status?: number }).status === 409;
}

/** The sync route's OTHER 409: no account ticked and no Plex copy left to
 * remove. Mirrors `_NOTHING_TO_SYNC` in backend/app/api/playlists.py word for
 * word, because the status alone cannot tell it from "Connect Plex first" and
 * sending this user to Settings would point at a connection that works. */
const NOTHING_TO_SYNC = "Tick a Plex account first.";

function isNothingToSync(err: unknown): boolean {
  return isPlexNotConfigured(err) && (err as { detail?: unknown }).detail === NOTHING_TO_SYNC;
}

/** What the owner's row is called while `/api/plex/users` has not answered
 * (loading, failed, or Plex not connected). The row itself never waits on the
 * list: it is bound to `sync_to_owner`, which the playlist carries. Inside a
 * sentence (the announcements) it is lowercased: "Unticked your account". */
const OWNER_FALLBACK_NAME = "Your account";

/** An unticked account that still has a recorded copy: the next sync removes
 * it (the server de-targets every recorded account that is not ticked). Leads
 * with the trigger, because the copy is still there until then. */
const REMOVED_AT_NEXT_SYNC: SyncStatus = { label: "Next sync removes its copy", tone: "warning" };

/** The hint beside the account boxes when there is nothing for Sync to do —
 * shown when the page knows it (Sync disabled) and when the server's 409 says
 * so, in the same quiet words either way. */
const TICK_AN_ACCOUNT = "Tick an account to sync.";

/** Debounce window for coalescing a rapid burst of Plex target toggles into one
 * save (so a flurry of checkbox clicks collapses to a single PATCH). */
const TARGET_SAVE_DEBOUNCE_MS = 350;

/** Swap the row identified by `uid` with its neighbor in `dir` (-1 up / +1
 * down), keyed by uid rather than a captured index so it composes with a
 * background reseed that landed between the click and the state update. A no-op
 * when the row or its neighbor is no longer present. */
function swapByUid(list: PlaylistTrack[], uid: string, dir: -1 | 1): PlaylistTrack[] {
  const i = list.findIndex((t) => t.uid === uid);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= list.length) {
    return list;
  }
  const next = [...list];
  [next[i], next[j]] = [next[j], next[i]];
  return next;
}

/** Set equality by membership (order-independent) — tells whether the persisted
 * target set has caught up with the latest desired one. */
function sameSet(a: Set<string>, b: Set<string>): boolean {
  if (a.size !== b.size) {
    return false;
  }
  for (const value of a) {
    if (!b.has(value)) {
      return false;
    }
  }
  return true;
}

/** The merge outcome as one announceable sentence, built from the SERVER's
 * counts. The client never recounts: the response is the authority on what
 * actually happened, and merge deliberately leaves Plex alone, so the sentence
 * ends by asking for the sync the "Out of date" status is about to demand. */
function mergeSummary(result: PlaylistMergeResult, sourceName: string): string {
  const added = `${result.added} ${result.added === 1 ? "track" : "tracks"}`;
  const skipped =
    result.skipped_duplicates > 0 ? `, skipped ${result.skipped_duplicates} already here` : "";
  const deleted = result.source_deleted ? `, and deleted ${sourceName}` : "";
  return `Merged ${sourceName}: added ${added}${skipped}${deleted}. Sync to Plex to push the change.`;
}

/** The two error lines a failed Plex-user load can take: a 409 means Plex is
 * not configured (point at Settings); anything else is a load failure (offer
 * the retry the ErrorState ships). */
function PlexUsersErrorLine({
  error,
  onRetry,
}: Readonly<{ error: unknown; onRetry: () => void }>) {
  if (isPlexNotConfigured(error)) {
    return (
      <li className="text-muted-foreground text-sm">
        Connect Plex in{" "}
        <Link to="/settings/integrations" className="focus-ring rounded-sm underline">
          Settings
        </Link>{" "}
        to choose who gets this playlist.
      </li>
    );
  }
  return (
    <li>
      <ErrorState
        variant="inline"
        message="Couldn’t load Plex accounts."
        onRetry={onRetry}
      />
    </li>
  );
}

/** A failed sync, in three kinds: nothing ticked and nothing left to remove
 * (no banner: the quiet `TICK_AN_ACCOUNT` hint beside the boxes says it, as
 * it does when the page knew first), Plex not connected (point at Settings),
 * and everything else — a 502 included, the one that says a removal did not
 * land — as the generic retry. */
function SyncErrorBanner({ error }: Readonly<{ error: unknown }>) {
  if (isNothingToSync(error)) {
    return null;
  }
  if (isPlexNotConfigured(error)) {
    return (
      <StatusBanner tone="destructive" icon={ErrorIcon}>
        Connect Plex in{" "}
        <Link to="/settings/integrations" className="focus-ring rounded-sm underline">
          Settings
        </Link>{" "}
        first.
      </StatusBanner>
    );
  }
  return (
    <StatusBanner tone="destructive" icon={ErrorIcon}>
      Couldn&rsquo;t sync to Plex. Try again.
    </StatusBanner>
  );
}

/** The "Delete playlist" confirm dialog, self-contained: it owns its own
 * useNavigate (to leave on success) and takes the page's delete mutation so
 * the pending/error state stays the page's single source. */
function DeletePlaylistDialog({
  playlist,
  remove,
  syncedPlexCopies,
}: Readonly<{
  playlist: PlaylistDetail;
  remove: ReturnType<typeof useDeletePlaylist>;
  syncedPlexCopies: number;
}>) {
  const navigate = useNavigate();
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Remove className="size-4" aria-hidden="true" /> Delete playlist
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete &ldquo;{playlist.name}&rdquo;?</AlertDialogTitle>
          <AlertDialogDescription>
            This removes the playlist and its exported file. Your tracks stay in the
            library.
            {Object.keys(playlist.plex ?? {}).length > 0 ? (
              <>
                {" "}
                This also removes it from Plex ({Object.keys(playlist.plex).length} account
                {Object.keys(playlist.plex).length === 1 ? "" : "s"}).
              </>
            ) : null}
            {/* Count only the copies that actually landed on Plex (have a
                recorded rating_key) — a failed/empty target holds a plex
                slot but has no copy to remove. Built as one string so the
                sentence reads exactly, uninterrupted by interpolation. */}
            {syncedPlexCopies > 0
              ? ` Also removes its ${syncedPlexCopies} synced Plex ${plural(syncedPlexCopies, "copy", "copies")} on Plex.`
              : null}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {remove.isError && (
          <p className="text-destructive text-sm" role="alert">
            Couldn&rsquo;t delete the playlist. Try again.
          </p>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={remove.isPending}
            onClick={(e) => {
              // Keep the dialog mounted while the DELETE is in flight: it
              // would otherwise auto-close on click, hiding the pending state
              // and any error. We navigate away ourselves on success.
              e.preventDefault();
              remove.mutate(playlist.id, {
                onSuccess: () => navigate("/playlists"),
              });
            }}
          >
            {remove.isPending ? (
              <>
                <Spinner className="size-4 animate-spin" aria-hidden="true" />
                Deleting&hellip;
              </>
            ) : (
              "Delete"
            )}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/** One account in the "Plex sync" list: its checkbox and, beside it, what is
 * true of its copy. Ticked, that is its sync status — even before its first
 * sync (state undefined → "Not synced yet"). Unticked with a recorded copy, it
 * is what the next sync will do to that copy. Unticked with none, nothing. */
function PlexTargetRow({
  name,
  checked,
  state,
  playlist,
  onToggle,
}: Readonly<{
  name: string;
  checked: boolean;
  state: PlexTargetState | undefined;
  playlist: PlaylistDetail;
  onToggle: () => void;
}>) {
  const statusId = useId();
  let status: SyncStatus | null = null;
  if (checked) {
    status = syncStatus(state, playlist, "Not synced yet");
  } else if (state) {
    status = REMOVED_AT_NEXT_SYNC;
  }
  return (
    // `items-start` with the box in a one-line-tall slot (StatusLine's recipe):
    // a name with no break point (`wrap-anywhere`) may wrap at 375px, and the
    // box stays beside its first line instead of drifting to the middle.
    <li className="flex items-start justify-between gap-3 text-sm">
      <label className="flex min-w-0 cursor-pointer items-start gap-2">
        <span className="flex h-lh shrink-0 items-center">
          <Checkbox
            checked={checked}
            onCheckedChange={onToggle}
            aria-label={name}
            aria-describedby={status ? statusId : undefined}
          />
        </span>
        <span className="font-medium wrap-anywhere">{name}</span>
      </label>
      {status && (
        <span id={statusId}>
          <StatusLine status={status} />
        </span>
      )}
    </li>
  );
}

/** The "Plex sync" list: the owner's own account first, then each shared
 * account, every one a checkbox with its own status — or, below the owner, the
 * error line when the account list failed to load.
 *
 * The owner's row is bound to the playlist's `sync_to_owner` (via `ownerChecked`)
 * and is always drawn, whatever the account list is doing: the list supplies
 * only the owner's NAME. A row that hid or unticked itself while the list
 * loaded or failed would invite — or send — the one save that deletes the
 * owner's copy at the next sync. */
function PlexTargetList({
  playlist,
  plexUsers,
  targetIds,
  ownerChecked,
  toggleTarget,
  toggleOwner,
}: Readonly<{
  playlist: PlaylistDetail;
  plexUsers: ReturnType<typeof usePlexUsers>;
  targetIds: Set<string>;
  ownerChecked: boolean;
  toggleTarget: (user: { id: string; name: string }) => void;
  toggleOwner: (name: string) => void;
}>) {
  const users = plexUsers.data?.users ?? [];
  const ownerName = users.find((user) => user.owner)?.name;
  return (
    <ul className="flex flex-col gap-2">
      <PlexTargetRow
        name={ownerName ?? OWNER_FALLBACK_NAME}
        checked={ownerChecked}
        state={playlist.plex?.admin}
        playlist={playlist}
        onToggle={() => toggleOwner(ownerName ?? OWNER_FALLBACK_NAME.toLowerCase())}
      />
      {plexUsers.isError ? (
        <PlexUsersErrorLine
          error={plexUsers.error}
          onRetry={() => void plexUsers.refetch()}
        />
      ) : (
        users
          .filter((user) => !user.owner)
          .map((user) => (
            <PlexTargetRow
              key={user.id}
              name={user.name}
              checked={targetIds.has(user.id)}
              state={playlist.plex?.[user.id]}
              playlist={playlist}
              onToggle={() => toggleTarget(user)}
            />
          ))
      )}
    </ul>
  );
}

/** What the live region says when an account is ticked or unticked. Unticking
 * one that has a copy says what the row now shows: the next sync removes it
 * ("Unticked", so the sentence does not say "remove" twice). */
function toggleAnnouncement(name: string, wasChecked: boolean, hasCopy: boolean): string {
  if (!wasChecked) {
    return `Added ${name} to Plex sync`;
  }
  return hasCopy
    ? `Unticked ${name}. ${REMOVED_AT_NEXT_SYNC.label}`
    : `Removed ${name} from Plex sync`;
}

/** What the live region says after a sync. With the owner ticked it is the
 * owner's copy, in the words its row shows. With the owner unticked it is the
 * playlist's whole Plex state, in the list row's aggregate (read on the detail
 * wire); and when no copy is left at all, the sync's one job was removing the
 * `copiesBefore` copies that existed when it started — counted as the delete
 * dialog counts them (a recorded ratingKey), so a failed entry that never made
 * a copy is not reported as one removed. */
function syncOutcomeLabel(updated: PlaylistDetail, copiesBefore: number): string {
  if (updated.sync_to_owner) {
    return syncStatus(updated.plex?.admin, updated, "Not synced to Plex").label;
  }
  const removed =
    copiesBefore === 0
      ? "No copies to remove"
      : `${copiesBefore} ${plural(copiesBefore, "copy", "copies")} removed`;
  return playlistSyncStatus(updated, "detail")?.label ?? removed;
}

export function PlaylistDetailPage() {
  const { playlistId } = useParams<{ playlistId: string }>();
  const id = playlistId ?? "";
  const { data, isPending, isError, refetch } = usePlaylist(id);
  // Cold-load focus repair (see useDeferredH1Focus).
  useDeferredH1Focus(!isPending && !isError);

  if (isPending) {
    return (
      <PageSkeleton announce="Loading playlist…">
        <DetailSkeleton />
      </PageSkeleton>
    );
  }
  if (isError) {
    return (
      <div className="flex flex-col gap-6">
        <BackLink to="/playlists" label="Playlists" />
        <ErrorState
          message="Couldn’t load this playlist"
          onRetry={() => void refetch()}
        />
      </div>
    );
  }
  return <PlaylistDetailView playlist={data} />;
}

function PlaylistDetailView({ playlist }: Readonly<{ playlist: PlaylistDetail }>) {
  const rename = useRenamePlaylist(playlist.id);
  const remove = useDeletePlaylist();
  const reorder = useReorderTracks(playlist.id);
  const removeEntry = useRemoveEntry(playlist.id);
  const resolve = useResolveEntry(playlist.id);
  const sync = useSyncPlaylist(playlist.id);
  const plexUsers = usePlexUsers();
  const setTargets = useSetTargets(playlist.id);

  const [editingName, setEditingName] = useState(false);
  const [draftName, setDraftName] = useState(playlist.name);

  // Inline "Edit artwork" disclosure (album CoverEditPanel idiom): opening moves
  // focus into the panel; closing from the toggle returns focus to it.
  const [editingArtwork, setEditingArtwork] = useState(false);
  const artworkPanelRef = useRef<HTMLDivElement>(null);
  const artworkToggleRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (editingArtwork) artworkPanelRef.current?.focus();
  }, [editingArtwork]);
  const closeArtworkPanel = () => {
    setEditingArtwork(false);
    artworkToggleRef.current?.focus();
  };

  // The one pending entry whose match picker is open (uid), or null. A single
  // shared picker is driven off this — clicking a row's "Match…" arms it, the
  // pick resolves that uid and disarms.
  const [matchUid, setMatchUid] = useState<string | null>(null);

  // The merge dialog. Mounted only while open - nothing here needs it before
  // then. Its own usePlaylists() is disabled while closed as well, so neither
  // path can fire GET /api/playlists off a page that merely CAN merge.
  const [mergeOpen, setMergeOpen] = useState(false);

  // Local copy of the tracklist so reorder/remove update the UI immediately
  // (optimistic) and keyboard focus can be restored deterministically once the
  // new row order has rendered — instead of waiting on the refetch round-trip.
  // Re-seeded whenever the server hands back a fresh tracklist.
  const [tracks, setTracks] = useState(playlist.tracks);
  useEffect(() => {
    setTracks(playlist.tracks);
  }, [playlist.tracks]);

  // Optimistic copy of the fan-out target set so a toggled checkbox reflects
  // intent immediately (no wait on the PATCH round-trip) and stays ENABLED while
  // the save is in flight — disabling it on a shared `isPending` would strand
  // keyboard focus and block every other checkbox.
  const [targetIds, setTargetIds] = useState(() => new Set(playlist.target_plex_users));
  // The owner's own tick, the same way: optimistic, seeded from `sync_to_owner`
  // and from nothing else (never from the Plex account list).
  const [ownerChecked, setOwnerChecked] = useState(playlist.sync_to_owner);
  // The latest DESIRED set (updated synchronously on every toggle) plus the
  // plumbing that guarantees at most ONE target PATCH is ever in flight, always
  // carrying the final set. Without this, a rapid A-then-B burst fires two
  // concurrent full-list PATCHes ([A] then [A,B]); if the backend settles them
  // out of order the server lands on a subset and the settle-refetch reseeds the
  // checkboxes to it — silently dropping the target the user just enabled. The
  // owner's tick rides in the same PATCH, so it shares the same guarantee.
  const desiredTargets = useRef(new Set(playlist.target_plex_users));
  const desiredOwner = useRef(playlist.sync_to_owner);
  const targetsDirty = useRef(false); // a change is scheduled or mid-save
  const targetsInFlight = useRef(false); // a PATCH is currently running
  const targetsTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The same "scheduled or mid-save" fact as `targetsDirty`, as render state:
  // Sync is unavailable while it holds, because the server would sync the
  // ticks it last SAVED, not the boxes on screen (an owner re-ticked during
  // the debounce had its copy deleted that way).
  const [targetsUnsaved, setTargetsUnsaved] = useState(false);
  const markTargetsDirty = (dirty: boolean) => {
    targetsDirty.current = dirty;
    setTargetsUnsaved(dirty);
  };
  // The playlist as last rendered, for the save's error arm, which runs after
  // the render that scheduled it. `useSetTargets` writes each saved echo into
  // the cache, so after any successful save this already holds what the
  // server saved, without waiting on the settle refetch.
  const playlistRef = useRef(playlist);
  playlistRef.current = playlist;
  // The owner flag the server last SAVED, as far as this page knows: set on
  // every reseed and, synchronously, from each save's echo. A save sends the
  // owner flag only when the box differs from it (see `flushTargets`).
  const savedOwner = useRef(playlist.sync_to_owner);

  /** Show the server's SAVED ticks: the boxes and the desired set both. */
  function reseedTargets(saved: PlaylistDetail) {
    const fromServer = new Set(saved.target_plex_users);
    desiredTargets.current = fromServer;
    setTargetIds(fromServer);
    desiredOwner.current = saved.sync_to_owner;
    savedOwner.current = saved.sync_to_owner;
    setOwnerChecked(saved.sync_to_owner);
  }

  // Re-seed the optimistic set from the server ONLY when we've no change of our
  // own outstanding. Otherwise a settle/refetch that lands a stale subset would
  // revert a checkbox the user just toggled (the dropped-target bug). Once our
  // save is fully persisted (targetsDirty cleared) the next refetch reseeds.
  // A FAILED save reseeds from its own error arm (`flushTargets`): its settle
  // refetch returns equal data, which TanStack's structural sharing hands back
  // as the same references, so this effect does not re-run for it.
  useEffect(() => {
    if (targetsDirty.current) {
      return;
    }
    reseedTargets(playlistRef.current);
  }, [playlist.target_plex_users, playlist.sync_to_owner]);

  // Drop any pending debounce on unmount.
  useEffect(() => {
    return () => {
      if (targetsTimer.current) {
        clearTimeout(targetsTimer.current);
      }
    };
  }, []);

  // Single polite live region for action-outcome announcements (kept alongside
  // the sonner toasts — the toast layer is the sighted-user channel, this
  // region is the assistive-tech one).
  const [statusMsg, setStatusMsg] = useState("");
  // How many announcements this region has made. A screen reader hears a live
  // region only when its content CHANGES; two consecutive identical outcomes —
  // the exact repair loop this region exists for (sync, hear the result, fix
  // the cause, sync again — where the second sync still reports the same
  // failure) — would set an identical string, React would bail, the DOM would
  // never mutate, and assistive tech would hear nothing at all on "still
  // broken". So every announcement also appends a run of zero-width spaces
  // (invisible, unpronounced — the same trick React Native ships in its
  // LiveRegion), and the run's LENGTH varies with the announcement count, so
  // every announcement renders different text even when its visible words are
  // byte-identical to the previous one. The region itself stays persistently
  // mounted (repo a11y doctrine: never conditionally mount a live region — a
  // region that arrives with its text is not announced).
  const [announcementSeq, setAnnouncementSeq] = useState(0);
  const announce = useCallback((message: string) => {
    setStatusMsg(message);
    setAnnouncementSeq((n) => n + 1);
  }, []);

  // Focus restoration for the mutating tracklist — the shared hook generalizes
  // the page's old pendingFocus engine. Controls register as
  // `${trackId}:up|down|remove`; the empty state registers as "empty".
  const { register, requestFocus } = useFocusAfterMutation();

  // WHY (perf): PlaylistTrackRow is React.memo'd so a header-only state change
  // (rename keystroke, statusMsg live-region update, target toggle, artwork
  // panel) doesn't reconcile the whole tracklist — which can run to a few
  // thousand rows, each three icon Buttons. memo only holds if every callback a
  // row receives keeps a STABLE identity across a parent re-render, so we route
  // all row actions through ONE ref of the volatile deps (the live tracklist +
  // the mutations), refreshed each render, and hand the rows truly-stable
  // useCallback([]) handlers that read it. A rename keystroke then changes NO
  // row prop, so not one row re-renders.
  const rowDeps = useRef({ tracks, reorder, removeEntry, requestFocus, announce });
  rowDeps.current = { tracks, reorder, removeEntry, requestFocus, announce };

  function saveName() {
    const next = draftName.trim();
    if (next.length === 0 || next === playlist.name) {
      setEditingName(false);
      return;
    }
    rename.mutate({ name: next }, { onSuccess: () => setEditingName(false) });
  }

  /** Persist the latest desired target set. Single-flight: if a PATCH is already
   * running we do nothing (this re-fires on settle); if the desired set moved on
   * while the PATCH was in flight we save again until the server matches it — so
   * the last write always wins regardless of completion order. */
  function flushTargets() {
    if (targetsInFlight.current) {
      return;
    }
    const sending = [...desiredTargets.current];
    const sendingOwner = desiredOwner.current;
    targetsInFlight.current = true;
    setTargets.mutate(
      {
        targetPlexUsers: sending,
        // Only when the owner's box was changed on this page since the last
        // saved state. Otherwise the field is left out and the server keeps
        // its own value: a stale page (another tab changed the flag since
        // it loaded) never writes back an owner tick nobody touched here.
        syncToOwner: sendingOwner === savedOwner.current ? undefined : sendingOwner,
      },
      {
        onSettled: (saved, error) => {
          targetsInFlight.current = false;
          if (error || !saved) {
            // The save failed, so the server still holds what it last saved
            // (the cache holds each saved echo): show that, and drop any later
            // toggle waiting behind this one. A box left ticked over a saved
            // "unticked" is what a Sync then acts on.
            if (targetsTimer.current) {
              clearTimeout(targetsTimer.current);
              targetsTimer.current = null;
            }
            markTargetsDirty(false);
            reseedTargets(playlistRef.current);
            return;
          }
          savedOwner.current = saved.sync_to_owner;
          if (
            sameSet(desiredTargets.current, new Set(sending)) &&
            desiredOwner.current === sendingOwner
          ) {
            markTargetsDirty(false); // server caught up — reseed may resume
          } else {
            flushTargets(); // desired moved on mid-flight — converge with another save
          }
        },
      },
    );
  }

  /** Debounce the save so a burst of toggles collapses into one PATCH carrying
   * the final set. Marks the target set dirty up front so the reseed effect
   * won't clobber the in-progress change. */
  function scheduleTargetSave() {
    markTargetsDirty(true);
    if (targetsTimer.current) {
      clearTimeout(targetsTimer.current);
    }
    targetsTimer.current = setTimeout(() => {
      targetsTimer.current = null;
      flushTargets();
    }, TARGET_SAVE_DEBOUNCE_MS);
  }

  /** Add/remove a Plex Home user from this playlist's fan-out targets. Updates
   * the optimistic set + latest-desired ref immediately, then schedules a
   * debounced, single-flight PATCH of the new full list. Announces the specific
   * action (so consecutive saves re-announce) via the live region. A newly-added
   * account reads "Not synced yet" until the next sync pushes its copy. */
  function toggleTarget(user: { id: string; name: string }) {
    const checked = desiredTargets.current.has(user.id);
    const next = new Set(desiredTargets.current);
    if (checked) {
      next.delete(user.id);
    } else {
      next.add(user.id);
    }
    desiredTargets.current = next;
    setTargetIds(next);
    announce(toggleAnnouncement(user.name, checked, playlist.plex?.[user.id] !== undefined));
    scheduleTargetSave();
  }

  /** Tick or untick the owner's own account: the same optimistic, debounced,
   * single-flight save as `toggleTarget`, carried as `sync_to_owner` (never as
   * "admin" in the shared list, which the server strips). Unticked, the
   * owner's copy is removed at the next sync, exactly as a shared account's. */
  function toggleOwner(name: string) {
    const checked = desiredOwner.current;
    desiredOwner.current = !checked;
    setOwnerChecked(!checked);
    announce(toggleAnnouncement(name, checked, playlist.plex?.admin !== undefined));
    scheduleTargetSave();
  }

  /** Move the row identified by `uid` one slot in `dir`: reorder locally for
   * instant feedback, PUT the new full order, and refocus the moved row's move
   * button (falling back to its sibling button when the move lands it at an
   * end). Stable identity (useCallback []) so it doesn't defeat the row memo;
   * reads the live tracklist/mutation off `rowDeps` and derives position from
   * `uid` rather than a captured index, so it never closes over the array. */
  const onMove = useCallback((uid: string, dir: -1 | 1) => {
    const { tracks, reorder, requestFocus, announce } = rowDeps.current;
    const index = tracks.findIndex((t) => t.uid === uid);
    const target = index + dir;
    if (index < 0 || target < 0 || target >= tracks.length) {
      return;
    }
    const moved = tracks[index];
    const message = `Moved ${displayTitle(moved)} to position ${target + 1}`;
    announce(message);
    const dirKey = dir === -1 ? "up" : "down";
    const altKey = dir === -1 ? "down" : "up";
    requestFocus(`${moved.uid}:${dirKey}`, `${moved.uid}:${altKey}`);

    // Derive the optimistic order AND the PUT body from one snapshot (this
    // render's tracklist, read via the ref) so they can't diverge. A move is a
    // single deliberate action, so the click-time order is the intent; a
    // background reseed that lands between render and click self-heals on the
    // next refetch. (The rapid-edit resurrection guard that must stay uid-keyed
    // lives on the remove path, not here.)
    const prev = tracks;
    const next = swapByUid(tracks, moved.uid, dir);
    setTracks(next);
    reorder.mutate(
      next.map((t) => t.uid),
      {
        onSuccess: () => toast.success(message),
        onError: () => setTracks(prev),
      },
    );
  }, []);

  // The row the picker is armed for, and whether picking will REPLACE a live
  // track rather than fill an empty slot. An unavailable row has an item id but
  // nothing behind it, so it is not a replacement either - only a row that is
  // resolved AND present is.
  const armed = matchUid === null ? null : (tracks.find((t) => t.uid === matchUid) ?? null);
  const armedReplaces = armed !== null && !armed.pending && armed.available;

  /** Point the armed entry at the picked library track, keeping its position.
   * On success the mutation swaps the detail cache (which reseeds the local
   * tracklist); the picker disarms either way. */
  function handlePick(itemId: number) {
    const entryUid = matchUid;
    if (entryUid === null) {
      return;
    }
    const replaces = armedReplaces;
    resolve.mutate(
      { entryUid, itemId },
      {
        onSuccess: () =>
          announce(
            replaces
              ? "Replaced the track; the row kept its position"
              : "Matched the track to your library",
          ),
      },
    );
    setMatchUid(null);
  }

  /** Arm the shared match picker for row `uid` — any row that needs attention,
   * not just a pending one: a pending import, a row whose beets item is gone,
   * or a resolved row the last Plex sync could not place. Stable identity so it
   * doesn't defeat the row memo. */
  const onMatch = useCallback((uid: string) => setMatchUid(uid), []);

  /** Remove the row identified by `uid`. On success announce + toast it and
   * move focus to a surviving sibling (the row that shifts up into its slot,
   * else the previous row, else the empty state). The local `setTracks` runs in
   * the SAME handler as `requestFocus` so the commit the hook fulfils the
   * request on already has the survivor list / empty state mounted (the refetch
   * reseed lands later and is a no-op for focus). Stable identity (useCallback
   * []) and uid-keyed (reads the live tracklist off `rowDeps`) so it neither
   * defeats the row memo nor closes over a captured index/array. */
  const onRemove = useCallback((uid: string) => {
    const { tracks, removeEntry, announce } = rowDeps.current;
    const removed = tracks.find((t) => t.uid === uid);
    if (!removed) {
      return;
    }
    removeEntry.mutate(removed.uid, {
      onSuccess: () => {
        const message = `Removed ${displayTitle(removed)}`;
        announce(message);
        toast.success(message);
        // Drop THIS uid from the LATEST state AND choose the focus target from
        // that same post-removal list. Two rapid removes each remove their own
        // row, so neither resurrects the other's; and because the empty/survivor
        // decision reads the post-removal length, two removes-to-empty let the
        // last one see length 0 and land on the empty state (a decision off the
        // stale render list would leave neither seeing 0). requestFocus only
        // stores the key, so it's safe to call from the updater.
        setTracks((cur) => {
          const at = cur.findIndex((t) => t.uid === removed.uid);
          if (at < 0) {
            return cur; // already gone (e.g. a double-fire) — leave focus be
          }
          const nextList = cur.filter((t) => t.uid !== removed.uid);
          if (nextList.length === 0) {
            requestFocus("empty");
          } else {
            requestFocus(`${nextList[Math.min(at, nextList.length - 1)].uid}:remove`);
          }
          return nextList;
        });
      },
    });
  }, []);

  // Count unmatched (pending) rows from the local tracklist so the header stays
  // in step with optimistic add/remove/resolve edits, not the last server body.
  const unmatchedCount = tracks.filter((t) => t.pending).length;

  // Which library items the last sync couldn't place on Plex. Memoized on the
  // server body so a header-only re-render hands every row the SAME primitive
  // (usually undefined) and the row memo keeps holding.
  const plexMisses = useMemo(() => plexMissesByItem(playlist), [playlist]);

  // Which items a checked account's Plex share hides, as one chip per row. The
  // user list only supplies names and share filters; the chip shows without it
  // (see `notSharedChip`). Ticking an unrelated account rebuilds this map, so
  // the row compares its chip by `key` (`sameRowProps`), not by identity: a row
  // whose words did not change does not re-render.
  const plexUserList = plexUsers.data?.users;
  const plexUsersById = useMemo(
    () => new Map((plexUserList ?? []).map((user) => [user.id, user])),
    [plexUserList],
  );
  const notShared = useMemo(
    () => notSharedByItem(playlist, targetIds, plexUsersById),
    [playlist, targetIds, plexUsersById],
  );

  // How many Plex copies actually exist for this playlist — targets whose sync
  // recorded a rating_key. Drives the delete-dialog's honest "…N synced Plex
  // copies…" line (a failed/empty target has a slot but no copy on Plex).
  const syncedPlexCopies = Object.values(playlist.plex ?? {}).filter(
    (state) => state.rating_key,
  ).length;

  // A sync with no account ticked has one job: removing the copies recorded
  // for the accounts unticked since. With none recorded there is nothing to
  // do, and the server refuses it (409 "Tick a Plex account first."). Its test
  // is any recorded account, not only those with a ratingKey: the server
  // de-targets every recorded entry. Read off the optimistic ticks, so the
  // button follows the boxes the moment they change.
  const recordedEntries = Object.keys(playlist.plex ?? {}).length;
  const nothingTicked = !ownerChecked && targetIds.size === 0;
  const nothingToSync = nothingTicked && recordedEntries === 0;
  const nothingToSyncId = useId();
  // The same hint when the server's 409 said it first (the page's record was
  // stale): the quiet words beside the boxes, not a red alert. Only while
  // nothing is ticked: TanStack keeps a mutation's error until its next run,
  // so the 409 alone would leave the hint beside a box just ticked.
  const showTickHint =
    nothingTicked && (nothingToSync || (sync.isError && isNothingToSync(sync.error)));

  return (
    <section className="flex flex-col gap-6" aria-label="Playlist">
      <BackLink to="/playlists" label="Playlists" />

      <p className="sr-only" role="status" aria-live="polite">
        {statusMsg}
        {statusMsg ? "\u200B".repeat((announcementSeq - 1) % 4 + 1) : ""}
      </p>

      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-4">
          <PlaylistCover
            playlist={playlist}
            className="border-border size-24 shrink-0 rounded-xl border"
          />
          <div className="flex min-w-0 flex-col gap-2">
          {editingName ? (
            <div className="flex items-center gap-2">
              <Input
                value={draftName}
                onChange={(e) => setDraftName(e.target.value)}
                aria-label="Playlist name"
                className="h-9 w-64 max-w-full"
                autoFocus
                onKeyDown={(e) => {
                  if (e.key === "Enter") saveName();
                  if (e.key === "Escape") setEditingName(false);
                }}
              />
              <Button
                size="icon-sm"
                onClick={saveName}
                disabled={rename.isPending}
                aria-label="Save name"
              >
                <Success className="size-4" aria-hidden="true" />
              </Button>
              <Button
                size="icon-sm"
                variant="ghost"
                onClick={() => {
                  setDraftName(playlist.name);
                  setEditingName(false);
                }}
                aria-label="Cancel rename"
              >
                <Close className="size-4" aria-hidden="true" />
              </Button>
            </div>
          ) : (
            <div className="flex items-center gap-2">
              {/* THE page h1 (detail-page rule: dynamic titles render their own
                  h1 at the page scale instead of PageHeader; tabIndex -1 keeps
                  RouteAnnouncer's focus contract). */}
              <h1
                tabIndex={-1}
                className="font-display text-display truncate font-semibold tracking-tight"
                title={playlist.name}
              >
                {playlist.name}
              </h1>
              <Button
                size="icon-sm"
                variant="ghost"
                onClick={() => {
                  setDraftName(playlist.name);
                  setEditingName(true);
                }}
                aria-label="Edit name"
              >
                <Edit className="size-4" aria-hidden="true" />
              </Button>
            </div>
          )}
          <p className="text-muted-foreground text-sm tabular-nums">
            {tracks.length} {tracks.length === 1 ? "track" : "tracks"}
            {unmatchedCount > 0 ? ` · ${unmatchedCount} unmatched` : ""}
          </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            ref={artworkToggleRef}
            variant="outline"
            size="sm"
            onClick={() => setEditingArtwork((v) => !v)}
            aria-expanded={editingArtwork}
            aria-controls="playlist-artwork-panel"
          >
            <Cover className="size-4" aria-hidden="true" /> Edit artwork
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              const copiesBefore = syncedPlexCopies;
              sync.mutate(undefined, {
                // Announce the real outcome (synced / N not in Plex / no
                // matching tracks) instead of a blanket "complete" — derived
                // from the same label the visible status line shows. A sync
                // that leaned on the weaker matching says so as well; one that
                // did not adds nothing, so the healthy case is announced in
                // exactly the words it always was.
                onSuccess: (updated) => {
                  const label = syncOutcomeLabel(updated, copiesBefore);
                  const note = matchAnnouncement(matchBreakdown(updated));
                  // Exactly one full stop at the seam. Most labels are
                  // fragments ("Synced") that need one; a server-authored error
                  // label is already a sentence and brings its own — a pairing
                  // only a failed push whose tally survived on another target
                  // produces.
                  const head = label.endsWith(".") ? label : `${label}.`;
                  announce(note ? `Plex sync: ${head} ${note}` : `Plex sync: ${label}`);
                },
              });
            }}
            // Also unavailable while a tick change is unsaved or mid-save: the
            // server syncs the ticks it has SAVED, not the boxes on screen.
            disabled={sync.isPending || nothingToSync || targetsUnsaved}
            aria-describedby={nothingToSync ? nothingToSyncId : undefined}
          >
            {sync.isPending ? (
              <>
                <Spinner className="size-4 animate-spin" aria-hidden="true" />
                Syncing&hellip;
              </>
            ) : (
              <>
                <Refresh className="size-4" aria-hidden="true" /> Sync to Plex
              </>
            )}
          </Button>

          <Button variant="outline" size="sm" onClick={() => setMergeOpen(true)}>
            <Merge className="size-4" aria-hidden="true" /> Merge another playlist into this
            one&hellip;
          </Button>

          <DeletePlaylistDialog
            playlist={playlist}
            remove={remove}
            syncedPlexCopies={syncedPlexCopies}
          />
        </div>
      </header>

      {editingArtwork && (
        <div
          id="playlist-artwork-panel"
          ref={artworkPanelRef}
          tabIndex={-1}
          className="outline-none"
        >
          <ArtworkEditPanel playlist={playlist} onClose={closeArtworkPanel} />
        </div>
      )}

      {/* Error stack — rename stays form-adjacent inline text; the list/sync
          mutation failures ride StatusBanner (tone=destructive ⇒ role=alert). */}
      {rename.isError && (
        <p className="text-destructive text-sm" role="alert">
          Couldn&rsquo;t rename the playlist. Try again.
        </p>
      )}
      {reorder.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          Couldn&rsquo;t save the new order. Try again.
        </StatusBanner>
      )}
      {removeEntry.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          Couldn&rsquo;t remove the track. Try again.
        </StatusBanner>
      )}
      {resolve.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          Couldn&rsquo;t match the track. Try again.
        </StatusBanner>
      )}
      {sync.isError && <SyncErrorBanner error={sync.error} />}
      {setTargets.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          Couldn&rsquo;t save the Plex accounts. Try again.
        </StatusBanner>
      )}

      <section
        className="flex flex-col gap-2 rounded-xl border p-4"
        aria-label="Plex sync"
      >
        <SectionLabel>Plex sync</SectionLabel>
        <PlexTargetList
          playlist={playlist}
          plexUsers={plexUsers}
          targetIds={targetIds}
          ownerChecked={ownerChecked}
          toggleTarget={toggleTarget}
          toggleOwner={toggleOwner}
        />
        {/* Why "Sync to Plex" is disabled (or why the server refused it),
            beside the boxes that change it, and named by the button's
            aria-describedby. */}
        {showTickHint && (
          <p id={nothingToSyncId} className="text-muted-foreground text-sm">
            {TICK_AN_ACCOUNT}
          </p>
        )}
        {/* Sits below the per-target list because it describes the one library
            lookup they all share, not any single account's push. */}
        <MatchSummary playlist={playlist} />
      </section>

      {tracks.length === 0 ? (
        <EmptyTracks register={register} />
      ) : (
        <div className="@container/tracks">
          <Table className={STACKED_TABLE}>
            <TableHeader className={STACKED_SUBGRID}>
              <TableRow className={STACKED_SUBGRID}>
                {/* While stacked, a column's width comes from its contents, so
                    the fixed widths step aside; `content-center` stands in for
                    the cell's `align-middle`, which a grid item ignores. The
                    Actions header leaves the grid (it is read, not seen) so it
                    does not claim a track. */}
                <TableHead className={cn("w-12 pr-4 text-right @max-[28rem]/tracks:w-auto", STACKED_HEAD)}>
                  #
                </TableHead>
                <TableHead className={STACKED_HEAD}>Title</TableHead>
                <TableHead className={cn("w-20 text-right @max-[28rem]/tracks:w-auto", STACKED_HEAD)}>
                  Length
                </TableHead>
                <TableHead className="w-28 text-right @max-[28rem]/tracks:sr-only">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody className={STACKED_SUBGRID}>
              {tracks.map((track, index) => (
                <PlaylistTrackRow
                  key={track.uid}
                  track={track}
                  position={index + 1}
                  isFirst={index === 0}
                  isLast={index === tracks.length - 1}
                  onMove={onMove}
                  onRemove={onRemove}
                  onMatch={onMatch}
                  registerRef={register}
                  plexMiss={track.id != null ? plexMisses.get(track.id) : undefined}
                  notShared={track.id != null ? notShared.get(track.id) : undefined}
                />
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      {mergeOpen && (
        <MergePlaylistDialog
          target={playlist}
          open
          onOpenChange={setMergeOpen}
          onMerged={(result, sourceName) => announce(mergeSummary(result, sourceName))}
        />
      )}

      {/* One shared picker for whichever row is armed (matchUid). It is
          playlist-agnostic — it just hands back a library item id, which
          handlePick resolves onto the armed entry. The title and description
          say which of the two things the pick will do, because re-pointing a
          row that already has a track REPLACES it rather than adding one. */}
      <TrackMatchPicker
        open={matchUid !== null}
        onOpenChange={(next) => {
          if (!next) setMatchUid(null);
        }}
        onPick={(picked) => handlePick(picked.item_id)}
        title={armedReplaces ? "Point this row at another track" : "Match to a library track"}
        // Only the replacement wording is passed; the other case is the
        // picker's own default, so the sentence lives in exactly one place.
        description={
          armedReplaces
            ? "Search your library and pick the track this row should point to instead. It replaces the current track and keeps its position."
            : undefined
        }
      />
    </section>
  );
}

/** Client-side cap on a picked playlist cover, mirroring the route's own guard.
 * Keep in sync with `_MAX_ARTWORK_BYTES` in backend/app/api/playlists.py — this
 * is 8 MB, NOT the 10 MB the album-cover and artist-portrait routes allow, and
 * that difference is deliberate (playlist collages are modest). The number is
 * copied rather than derived because the generated OpenAPI contract mentions
 * "the 8 MB limit" only in prose, so there is nothing machine-readable to read;
 * the backend symbol is named here so a grep for either side finds the other.
 *
 * Mirroring the SIZE predicate is exact: the server refuses on
 * `len(data) > _MAX_ARTWORK_BYTES` and `file.size` is those same bytes. There is
 * deliberately no matching TYPE guard, unlike CoverEditPanel and
 * ArtistImageEditPanel — the server does not read the declared content type at
 * all, it sniffs magic bytes (`_sniff_image_format`), so a check on `file.type`
 * would be a LOSSY mirror that refuses a real PNG whose OS-guessed type came
 * through empty. The 415 round-trip already answers that case in the server's
 * own words; only the oversize case is worth spending a client refusal on. */
const MAX_ARTWORK_BYTES = 8 * 1024 * 1024;

/** Inline artwork editor (album CoverEditPanel idiom, trimmed to what a
 * playlist needs): upload a custom JPEG/PNG cover, or remove it to fall back to
 * the album-cover collage. The upload endpoint takes raw bytes; the picker ships
 * the File straight through. A 415/413 surfaces the server's own reason. The
 * Plex "Out of date" signal follows the server-side `updated_at` bump on its own
 * — no extra staleness plumbing here. */
function ArtworkEditPanel({
  playlist,
  onClose,
}: Readonly<{
  playlist: PlaylistDetail;
  onClose: () => void;
}> ) {
  const upload = useUploadPlaylistArtwork(playlist.id);
  const removeArtwork = useDeletePlaylistArtwork(playlist.id);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // What just succeeded, so the panel can confirm the outcome inline (cleared
  // when a new action starts).
  const [outcome, setOutcome] = useState<"uploaded" | "removed" | null>(null);
  // Why a pick was refused before it ever reached the network (oversize file).
  // Separate from `upload.error` so it survives no round-trip and is cleared by
  // the next pick rather than by a mutation reset.
  const [pickError, setPickError] = useState<string | null>(null);
  const busy = upload.isPending || removeArtwork.isPending;

  return (
    <section
      aria-label="Edit artwork"
      className="flex flex-col gap-3 rounded-lg border p-4"
    >
      <p className="text-muted-foreground text-sm">
        Upload a custom cover (JPEG or PNG) for this playlist. It replaces the
        album-cover collage and is pushed to Plex on the next sync.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          onClick={() => fileInputRef.current?.click()}
          disabled={busy}
        >
          <Upload className="size-4" aria-hidden="true" />
          {upload.isPending ? "Uploading…" : "Upload an image…"}
        </Button>
        {playlist.artwork_hash && (
          <Button
            variant="outline"
            aria-label="Remove artwork"
            onClick={() => {
              setOutcome(null);
              setPickError(null);
              removeArtwork.mutate(undefined, {
                onSuccess: () => setOutcome("removed"),
              });
            }}
            disabled={busy}
          >
            <Remove className="size-4" aria-hidden="true" />
            {removeArtwork.isPending ? "Removing…" : "Remove"}
          </Button>
        )}
        <Button variant="ghost" onClick={onClose} disabled={busy}>
          Close
        </Button>
      </div>
      {/* Hidden native picker the "Upload an image…" button opens — the
          shadcn-idiomatic way to style a file input. Uploads on pick (no
          preview step): the header cover reflects the result after refetch. */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/jpeg,image/png"
        aria-label="Upload artwork image"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = ""; // allow re-picking the same file
          if (!file) return;
          setOutcome(null);
          // One refusal on screen at a time (the album and artist pickers clear
          // their notices the same way): without this, a prior 415 from the
          // server would sit in a second red banner beside the new client one.
          upload.reset();
          // Refuse an oversize file HERE, before a byte leaves the browser: the
          // route's 413 costs a full upload of a file it was always going to
          // reject, and answers with a raw server string. Same shape as the
          // album and artist pickers, at this route's own (lower) cap.
          if (file.size > MAX_ARTWORK_BYTES) {
            setPickError("That image is over 8 MB. Pick a smaller file.");
            return;
          }
          setPickError(null);
          upload.mutate(file, { onSuccess: () => setOutcome("uploaded") });
        }}
      />
      {pickError !== null && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          {pickError}
        </StatusBanner>
      )}
      {upload.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          {upload.error.message}
        </StatusBanner>
      )}
      {removeArtwork.isError && (
        <StatusBanner tone="destructive" icon={ErrorIcon}>
          {removeArtwork.error.message}
        </StatusBanner>
      )}
      {outcome !== null && !busy && (
        <output
          className="text-muted-foreground inline-flex items-center gap-1 text-sm"
        >
          <Success className="text-success size-4 shrink-0" aria-hidden="true" />
          {outcome === "uploaded" ? "Artwork updated." : "Artwork removed."}
        </output>
      )}
    </section>
  );
}

// Below 28rem of row (decisions 39, 41 and 125: one threshold for every row in
// the app) a track's actions take their own line under its title. A table cell
// cannot leave its column, so in that range the table lays out as a grid: the
// <table> sets three tracks (#, Title, Length) and thead, tbody and every tr
// are subgrids of it, so the columns stay aligned down the list as they do in
// a table, and the actions cell goes to a second line of its own row.
//
// The query is `@max-`, so at 28rem and up none of these classes apply and the
// list keeps the table layout it had. The container is a div around the table:
// CSS Containment says size containment "has no effect" on a table or any
// table-internal box (tr, td, tbody), and a container query needs it, so none
// of them can be the container (measured: each fails even `width >= 0px`). The
// div's width is the row's: the table is `w-full` and, while stacked, never
// wider.
const STACKED_TABLE =
  "@max-[28rem]/tracks:grid @max-[28rem]/tracks:grid-cols-[auto_minmax(0,1fr)_auto]";
const STACKED_SUBGRID =
  "@max-[28rem]/tracks:col-span-full @max-[28rem]/tracks:grid @max-[28rem]/tracks:grid-cols-subgrid";
const STACKED_HEAD = "@max-[28rem]/tracks:content-center";

interface PlaylistTrackRowProps {
  track: PlaylistTrack;
  position: number;
  isFirst: boolean;
  isLast: boolean;
  onMove: (uid: string, dir: -1 | 1) => void;
  onRemove: (uid: string) => void;
  onMatch: (uid: string) => void;
  registerRef: (key: string, el: HTMLButtonElement | null) => void;
  /** Set when the last Plex sync couldn't place this row's library item — a
   * primitive so the memo below still short-circuits an unrelated re-render. */
  plexMiss?: SharedMissReason;
  /** Set when a checked account's Plex share hides this row's track. Compared
   * by its `key`, not by identity (see `sameRowProps`). */
  notShared?: NotSharedChip;
}

/** The row memo's comparison: every prop by identity, except the sharing chip,
 * by what it says. The chip map is rebuilt whenever the checked accounts
 * change, so comparing chips by identity would re-render every hidden row on
 * an unrelated tick. */
function sameRowProps(prev: PlaylistTrackRowProps, next: PlaylistTrackRowProps): boolean {
  const keys = Object.keys(next) as Array<keyof PlaylistTrackRowProps>;
  if (keys.length !== Object.keys(prev).length) {
    return false;
  }
  return keys.every((key) =>
    key === "notShared"
      ? prev.notShared?.key === next.notShared?.key
      : Object.is(prev[key], next[key]),
  );
}

/** The chip a row wears when checked accounts' Plex shares hide its track,
 * and the popover that tapping or pressing it opens.
 *
 * A button, so the accounts are reachable by touch and keyboard, not only by
 * hover (Radix Tooltip does not open on touch). Its name is the visible words;
 * its description is the full sentence, so a screen reader hears both on
 * focus. The popover names each account with what its share's Music filter
 * allows or excludes when that is known, else carries the sentence itself.
 *
 * Names and labels come from Plex and may hold anything, markup or right-to-
 * left text included: they are rendered as React text, never as HTML. In the
 * popover's account list each name and label sits in a `<bdi>`, which holds a
 * bare direction override (measured in Chromium: a lone U+202E stays inside).
 * It is not a full guarantee: a name that itself carries an isolate closer
 * (U+2069) before an override breaks out and can still garble its own line.
 * The chip's label and the sentence (the description, and the popover when no
 * filter is known) are plain strings and NOT isolated at all. */
function NotSharedChipButton({ chip }: Readonly<{ chip: NotSharedChip }>) {
  const descriptionId = useId();
  return (
    <>
      <Popover>
        <PopoverTrigger asChild>
          {/* Capped, unlike the miss badge: an account name can be an email
              of any length, and Badge's `whitespace-nowrap` would widen the
              Title column until the row's actions scroll off (measured at
              768px). The label is cut to one line; the popover carries it
              whole. It is clamped rather than `truncate`d, breaking at any
              character, so the chip can still narrow below its cap: a
              `nowrap` label made the cap the Title column's minimum (and,
              on a phone, ran the chip past its cell into Length).
              Badge's outline variant hovers only as a link and keeps the
              browser outline beside its own focus ring, so a button chip
              adds its hover wash and drops the outline; `min-h-6` makes it
              the 24px target the app's controls keep (a `before:` hit area
              would be clipped by Badge's `overflow-hidden`). */}
          <Badge
            asChild
            variant="outline"
            className="border-warning text-warning hover:bg-warning/10 max-w-48 min-h-6 shrink-0 text-xs font-normal outline-none"
          >
            <button type="button" aria-describedby={descriptionId}>
              <span className="line-clamp-1 whitespace-normal break-all">{chip.label}</span>
            </button>
          </Badge>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          aria-label={chip.label}
          // The primitive ships `p-0` for content that brings its own layout
          // (the activity list); bare text needs the inset to clear the
          // border, and `w-72` would leave a one-account note mostly empty.
          className="flex w-auto max-w-80 flex-col gap-2 p-3 text-sm"
        >
          {chip.accounts ? (
            <>
              <ul className="flex flex-col gap-1">
                {chip.accounts.map((account) => (
                  <li key={account.id} className="break-words">
                    <bdi className="font-medium">{account.name}</bdi>
                    <ShareFilter
                      labels={account.labels}
                      excluded={account.excluded_labels}
                    />
                  </li>
                ))}
              </ul>
              <p className="text-muted-foreground">{shareRemedy(chip.accounts.length)}</p>
            </>
          ) : (
            <p className="break-words">{chip.title}</p>
          )}
        </PopoverContent>
      </Popover>
      <span id={descriptionId} hidden>
        {chip.title}
      </span>
    </>
  );
}

/** What one account's share filter allows or excludes, as the tail of its
 * line: " — allows only label “X”; excludes label “Y”". With no Music filter we
 * know of (it may hide the album some other way), the tail says only that the
 * share hides it. Repeats are dropped BEFORE counting, so `["A", "A"]` reads
 * "label “A”", not "labels". */
function ShareFilter({
  labels,
  excluded,
}: Readonly<{ labels: readonly string[]; excluded: readonly string[] }>) {
  const allowed = [...new Set(labels)];
  const blocked = [...new Set(excluded)];
  if (allowed.length === 0 && blocked.length === 0) {
    return <span className="text-muted-foreground"> — share hides it</span>;
  }
  return (
    <span className="text-muted-foreground">
      {" — "}
      {allowed.length > 0 && (
        <>
          allows only {plural(allowed.length, "label")}{" "}
          <QuotedLabels labels={allowed} joiner="or" />
        </>
      )}
      {allowed.length > 0 && blocked.length > 0 && "; "}
      {blocked.length > 0 && (
        <>
          excludes {plural(blocked.length, "label")} <QuotedLabels labels={blocked} joiner="and" />
        </>
      )}
    </span>
  );
}

/** Labels as a quoted English list ("A", "A or B", "A, B or C"), each isolated
 * in a `<bdi>`. Keyed by the label itself, so the caller passes them without
 * repeats. */
function QuotedLabels({
  labels: unique,
  joiner,
}: Readonly<{ labels: readonly string[]; joiner: "or" | "and" }>) {
  return unique.map((label, at) => {
    let separator = "";
    if (at > 0) {
      separator = at === unique.length - 1 ? ` ${joiner} ` : ", ";
    }
    return (
      <Fragment key={label}>
        {separator}“<bdi>{label}</bdi>”
      </Fragment>
    );
  });
}

// Memoized so a header-only re-render of PlaylistDetailView (rename keystroke,
// statusMsg live-region update, target toggle, artwork panel) doesn't reconcile
// every row of a potentially multi-thousand-row tracklist. The parent hands
// stable useCallback([]) handlers (onMove/onRemove/onMatch), primitives
// otherwise (position, isFirst, isLast, the Plex miss), the reseed-stable
// `track` object, and a sharing chip compared by content (`sameRowProps`) — so
// an unrelated header change touches no prop of an untouched row.
const PlaylistTrackRow = memo(function PlaylistTrackRow({
  track,
  position,
  isFirst,
  isLast,
  onMove,
  onRemove,
  onMatch,
  registerRef,
  plexMiss,
  notShared,
}: PlaylistTrackRowProps) {
  // A pending row (an import that didn't match a library track) keeps its slot
  // with remembered metadata. A resolved row whose beets item no longer resolves
  // keeps its slot too, greyed and labelled. Both read as "not a live library
  // track", so both are dimmed; the metadata line is shown for the live row and
  // the pending one (it's all we know), but not for a vanished resolved track
  // (there's nothing left to show). Which rows offer "Match…" is a wider
  // question than dimming and is decided by `canMatch` below — a resolved row
  // can be perfectly live and still need the action.
  const title = displayTitle(track);
  const showMeta = track.available || track.pending;

  // Offer the re-point action on any row that is not cleanly playable AND
  // placed: a pending import, a row whose beets item is gone, or a resolved row
  // the last Plex sync could not FIND on the server. A healthy row keeps no
  // action - one identical button per row down a 61-track playlist is noise.
  // (`!track.available` already covers pending today; the explicit term keeps
  // the three states legible if `_pending_row` ever changes.)
  // A collapsed duplicate is excluded on purpose: that row matched, and its
  // track is on Plex, so re-pointing it at some other track fixes nothing.
  // Removing the repeat is the only thing that changes the report, and every
  // row already offers Remove. A track an account's share hides never reaches
  // `plexMiss` at all (it is the sharing chip): it matched, and only the share
  // in Plex changes it.
  const canMatch =
    track.pending ||
    !track.available ||
    (plexMiss !== undefined && plexMiss !== "duplicate_collapsed");
  return (
    <TableRow
      className={cn(
        STACKED_SUBGRID,
        "@max-[28rem]/tracks:items-center",
        !track.available && "bg-muted/40",
      )}
    >
      <TableCell className="text-muted-foreground pr-4 text-right tabular-nums">
        {position}
      </TableCell>
      <TableCell>
        {/* A pending row carries the original source text (m3u line / file path
            / "plex:<name>") as a tooltip — for a bare-path entry it's the only
            "it was this" identity. Resolved rows have no source (title omitted). */}
        <div className="flex min-w-0 flex-col" title={track.source ?? undefined}>
          {/* flex-wrap drops the badges and chips under the title when they
              don't fit beside it, instead of adding their width to the title's.
              The title and the meta line WRAP rather than truncate: `truncate`
              cannot narrow an auto-layout table column (a 475px title stayed
              whole and set the column, and the actions scrolled off). Wrapping
              at any character drops the title's and meta line's share of the
              column's minimum to one character (the nowrap badges still set
              theirs), while the preferred width is still the whole line, so a
              list whose rows all fit is laid out as before. */}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span
              className={cn(
                "min-w-0 font-medium whitespace-normal wrap-anywhere",
                !track.available && "text-muted-foreground italic",
              )}
            >
              {title}
            </span>
            {track.pending ? (
              <Badge variant="secondary" className="shrink-0 text-xs font-normal">
                Pending
              </Badge>
            ) : (
              !track.available && (
                <Badge variant="outline" className="shrink-0 text-xs font-normal">
                  unavailable
                </Badge>
              )
            )}
            {/* The row is in the library but the last sync couldn't put it on
                the Plex copy as this playlist asks (the status count says how
                many, this says WHICH and what happened). The label comes from
                the reason, because the reasons are not one story: two are
                absences, one is a track Plex HAS. The sr-only phrase is the
                announced carrier — a Badge renders a generic <span>, where
                `title`/`aria-label` are not reliably announced, so the badge is
                hidden from the tree and keeps `title` for sighted hover (the
                album page's idiom). Skipped when the beets item is gone: a Plex
                note is noise on top of "unavailable". */}
            {plexMiss && track.available && (
              <>
                <span className="sr-only">
                  {MISS_BADGES[plexMiss]}: {MISS_TITLES[plexMiss]}
                </span>
                <Badge
                  variant="outline"
                  aria-hidden="true"
                  className="border-warning text-warning shrink-0 text-xs font-normal"
                  title={MISS_TITLES[plexMiss]}
                >
                  {MISS_BADGES[plexMiss]}
                </Badge>
              </>
            )}
            {/* A checked account's Plex share hides this track. Its own chip,
                not a miss badge: the track is on Plex and every other account
                has it, so it is a fact about the account, not the library.
                Unlike the miss badge it is a button: the fact here is WHO, and
                that must be reachable without hover. Skipped on a vanished
                item for the same reason as the miss badge. */}
            {notShared && track.available && <NotSharedChipButton chip={notShared} />}
          </div>
          {showMeta && (
            <span className="text-muted-foreground text-sm whitespace-normal wrap-anywhere">
              {track.artist}
              {track.album && (
                <>
                  <span aria-hidden="true">{SEGMENT_SEP}</span>
                  {track.album}
                </>
              )}
            </span>
          )}
        </div>
      </TableCell>
      <TableCell className="text-muted-foreground text-right tabular-nums">
        {formatDuration(track.duration_seconds)}
      </TableCell>
      {/* While stacked, the actions take the row's second line, starting at
          the title's edge past the `#` gutter (decision #125; the review and
          import rows start theirs under the cover). The title cell's bottom
          padding is the gap above them. Remove gets the same extra space
          Match… has, but only while stacked: under a thumb it sits next to
          Move down, and it has no confirm. */}
      <TableCell className="@max-[28rem]/tracks:col-[2/-1] @max-[28rem]/tracks:row-start-2 @max-[28rem]/tracks:pt-0">
        <div className="flex items-center justify-end gap-1 @max-[28rem]/tracks:justify-start">
          {canMatch && (
            <Button
              size="sm"
              variant="outline"
              className="mr-1"
              onClick={() => onMatch(track.uid)}
              aria-label={`Match ${title}`}
            >
              Match&hellip;
            </Button>
          )}
          <Button
            ref={(el) => registerRef(`${track.uid}:up`, el)}
            size="icon-sm"
            variant="ghost"
            onClick={() => onMove(track.uid, -1)}
            disabled={isFirst}
            aria-label={`Move ${title} up`}
          >
            <MoveUp className="size-4" aria-hidden="true" />
          </Button>
          <Button
            ref={(el) => registerRef(`${track.uid}:down`, el)}
            size="icon-sm"
            variant="ghost"
            onClick={() => onMove(track.uid, 1)}
            disabled={isLast}
            aria-label={`Move ${title} down`}
          >
            <MoveDown className="size-4" aria-hidden="true" />
          </Button>
          <Button
            ref={(el) => registerRef(`${track.uid}:remove`, el)}
            size="icon-sm"
            variant="ghost"
            className="@max-[28rem]/tracks:ml-1"
            onClick={() => onRemove(track.uid)}
            aria-label={`Remove ${title}`}
          >
            <Remove className="size-4" aria-hidden="true" />
          </Button>
        </div>
      </TableCell>
    </TableRow>
  );
}, sameRowProps);

function EmptyTracks({
  register,
}: Readonly<{
  register: (key: string, el: HTMLElement | null) => void;
}> ) {
  return (
    // The wrapper (not the inner copy) is the focus target the remove-last-
    // track flow lands on — registered under the "empty" key so the shared
    // focus hook reaches it like any row control.
    <div
      tabIndex={-1}
      ref={(el) => register("empty", el)}
      className="focus-ring rounded-xl"
    >
      <EmptyState
        icon={MusicFallback}
        title="No tracks yet"
        body="Add some from an album or search."
        bordered
      />
    </div>
  );
}

/** Bones only — PageSkeleton owns the aria-hidden + the loading announcement. */
function DetailSkeleton() {
  return (
    <div className="flex flex-col gap-6">
      <Skeleton className="h-8 w-32" />
      <Skeleton className="h-8 w-64" />
      <div className="flex flex-col gap-2">
        {Array.from({ length: 6 }, (_, i) => (
          <div key={i} className="flex items-center gap-4 py-1">
            <Skeleton className="h-5 w-6 shrink-0" />
            <Skeleton className="h-5 flex-1" />
            <Skeleton className="ml-auto h-5 w-12 shrink-0" />
          </div>
        ))}
      </div>
    </div>
  );
}
