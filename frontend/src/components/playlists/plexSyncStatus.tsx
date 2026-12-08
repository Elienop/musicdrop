import type { Playlist } from "@/api/usePlaylists";
import { Error as ErrorIcon, Success, Warning } from "@/components/icons";
import { plural } from "@/lib/format";

/** Per-target Plex sync bookkeeping, as it appears on either the summary
 * (`Playlist` list rows) or the detail (`PlaylistDetail`) wire. The two carry
 * an identical `plex` shape, so this one alias serves both; the summary page
 * needs only `updated_at` + the target states, so it does not depend on the
 * heavier detail type. */
type PlexTargetState = Playlist["plex"][string];

/** A playlist as seen for sync status — both `Playlist` (list) and
 * `PlaylistDetail` satisfy this. Only `updated_at` is needed to judge
 * staleness; the target `state` is passed in separately. */
interface PlexPlaylistView {
  updated_at: string;
  plex?: Record<string, PlexTargetState>;
  /** Whether the owner's own account ("admin") is ticked. Unticked, its copy is
   * removed at the next sync, so it no longer speaks for the playlist. */
  sync_to_owner?: boolean;
}

/** Visual tone for a sync status, mapped to a leading icon + a semantic text
 * color so the state reads at a glance (the text label stays the non-color
 * carrier for screen readers / color-blind users). */
export type StatusTone = "success" | "warning" | "destructive" | "muted";

export interface SyncStatus {
  label: string;
  tone: StatusTone;
}

/** Which wire a `partial` state is read on, because the two carry different
 * detail and therefore support different (honest) wording.
 *
 * "detail" is the single-playlist response: it CARRIES `missing_tracks`, so
 * each miss's reason is known and the two kinds (a track Plex hasn't got vs. a
 * duplicate the Plex copy holds once) can be named apart.
 *
 * "summary" is the list wire: `missing_tracks` is deliberately EMPTY there, so
 * the absent-vs-duplicate split is unknowable — and opening the playlist
 * reveals the detail without any re-sync. Neither the "re-sync to see which"
 * hint nor the split is true of that wire, so only the wording that is true of
 * both kinds ("not on the Plex copy") is used. (An `empty` state needs no
 * mode: it is read off the tally and the count, which both wires carry.) */
export type SyncStatusMode = "detail" | "summary";

/** True when ISO instant `a` is strictly later than `b`. Compares parsed
 * instants (not raw strings) so it's robust to timezone-offset / sub-second
 * precision drift between the two timestamps. */
function isAfter(a: string, b: string): boolean {
  return new Date(a).getTime() > new Date(b).getTime();
}

/** How many of the carried miss identities are collapsed duplicates. They are
 * misses — a row of this playlist has no counterpart row on the Plex copy — but
 * they are not absences, so they are counted apart from the "not in Plex"
 * total rather than folded into it. */
function collapsedCount(misses: PlexTargetState["missing_tracks"]): number {
  return misses.filter((miss) => miss.reason === "duplicate_collapsed").length;
}

/** How many of the carried miss identities this ACCOUNT's Plex share hides.
 * Like a collapsed duplicate, the track is on Plex — only this account may not
 * see it — so it is counted apart from "not in Plex" too. The admin never
 * carries one, so this is zero on the owner's row. */
function notSharedCount(misses: PlexTargetState["missing_tracks"]): number {
  return misses.filter((miss) => miss.reason === "not_shared").length;
}

/** The `partial` label when the carried identities account for every miss, so
 * the split between the kinds is exact.
 *
 * They are named apart because they are different news: "not in Plex" is a
 * track the Plex library hasn't got, while a collapsed duplicate and a track
 * the account's share hides are tracks it HAS — a sync whose only misses are
 * repeats is not "2 not in Plex", which would be the same falsehood the row
 * badge refuses to tell, one level up.
 *
 * A clause is dropped when its count is zero; a state with none keeps the bare
 * count wording it has always had. "not shared" sits before the duplicate
 * clause because that one carries its own "; Plex keeps one of each" tail. */
function partialLabel(absent: number, notShared: number, collapsed: number): string {
  const clauses: string[] = [];
  if (absent > 0 || (collapsed === 0 && notShared === 0)) {
    clauses.push(`${absent} not in Plex`);
  }
  if (notShared > 0) {
    clauses.push(`${notShared} not shared`);
  }
  if (collapsed > 0) {
    clauses.push(
      `${collapsed} duplicate ${collapsed === 1 ? "row" : "rows"}; Plex keeps one of each`,
    );
  }
  return clauses.join("; ");
}

/** The `empty` arm of `syncStatus`: no track this target may see resolved, so
 * the sync touched nothing. Read the same way on both wires, off the tally and
 * the count, because the list wire strips the miss list but keeps both.
 *
 * `matched_by` is the SHARED resolution's tally (every match, repeats kept),
 * carried unfiltered on every account; `missing` is that account's matcher
 * misses plus one row per match its share hides. An `empty` state pushed
 * nothing, so every match it holds is hidden: `missing - matched` is exactly
 * the tracks Plex lacks. A record without a tally reads as 0 — it predates
 * `not_shared`, and was empty only when nothing matched. */
function emptyStatus(state: PlexTargetState): SyncStatus {
  const counts = state.matched_by;
  const matched = counts ? counts.path + counts.artist_title + counts.album_length : 0;
  const kept = Boolean(state.rating_key);
  // Nothing matched: for a whole playlist that is a wrong library path. Every
  // arm but one is a warning: the user asked for a push and got none, so the
  // no-copy-at-all outcome must not read quieter than the milder one. The
  // exception is a playlist with nothing to send in the first place (empty, or
  // only pending rows) and no copy to speak of: nothing went wrong.
  if (matched === 0) {
    if (kept && state.missing === 0) {
      // Nothing left to match (every track removed, or only pending rows), but
      // an earlier copy is still on Plex and no longer matches the playlist.
      return { label: "Nothing to sync; Plex copy left as is", tone: "warning" };
    }
    if (kept) {
      return { label: "No matching tracks; Plex copy left as is", tone: "warning" };
    }
    return state.missing === 0
      ? { label: "Nothing to sync", tone: "muted" }
      : { label: "No matching tracks; nothing sent to Plex", tone: "warning" };
  }
  // Some matched, every match is hidden, and the rest Plex lacks: say what is
  // true of both kinds without naming either.
  if (matched < state.missing) {
    return {
      label: kept ? "Nothing sent; Plex copy left as is" : "Nothing sent to Plex",
      tone: "warning",
    };
  }
  // Every miss is a match this account's share hides.
  return {
    label: kept ? "None shared; Plex copy left as is" : "None shared; nothing sent to Plex",
    tone: "warning",
  };
}

/** The one-line Plex sync status for one target (admin or a fan-out user).
 * "Out of date" wins when the playlist changed after this target's last push.
 * An absent/unknown state falls back to `notSyncedLabel` (e.g. a freshly-checked
 * target that hasn't synced yet).
 *
 * `mode` selects the wire the state came off (see `SyncStatusMode`): the
 * detail wire keeps the full, per-kind wording; the summary wire says only the
 * honest "not on the Plex copy", never "re-sync to see which" and never a split
 * it cannot know. The detail wording — and thus the detail page's rendered
 * output — is unchanged when `mode` is left at its "detail" default. */
export function syncStatus(
  state: PlexTargetState | undefined,
  playlist: PlexPlaylistView,
  notSyncedLabel: string,
  mode: SyncStatusMode = "detail",
): SyncStatus {
  if (!state) {
    return { label: notSyncedLabel, tone: "muted" };
  }
  if (state.synced_at != null && isAfter(playlist.updated_at, state.synced_at)) {
    return { label: "Out of date; re-sync", tone: "warning" };
  }
  switch (state.status) {
    case "ok":
      return { label: "Synced", tone: "success" };
    case "partial": {
      if (mode === "summary") {
        // List wire: `missing_tracks` is never carried here, so neither the
        // absent/duplicate split nor a re-sync remedy is true — opening the
        // playlist shows the detail. Say only what holds for both kinds.
        return { label: `${state.missing} not on the Plex copy`, tone: "warning" };
      }
      const marked = state.missing_tracks.length;
      const collapsed = collapsedCount(state.missing_tracks);
      const notShared = notSharedCount(state.missing_tracks);
      if (marked >= state.missing) {
        // Every miss is carried, so every reason is known: name the kinds.
        return {
          label: partialLabel(
            Math.max(state.missing - collapsed - notShared, 0),
            notShared,
            collapsed,
          ),
          tone: "warning",
        };
      }
      // Fewer carried identities than misses — the server caps the list
      // (MISSING_TRACKS_CAP). Only those rows can wear a badge, so say which
      // ones the badges cover; otherwise the unmarked remainder reads as fine.
      // The unmarked remainder's REASONS are unknown as well, so the total
      // can't be split here and mustn't be called absent: it takes the wording
      // that is true of every kind instead ("not on the Plex copy" covers a
      // track Plex hasn't got, a repeat of one it holds once, AND a track this
      // account's share hides). Guessing
      // from the visible slice would be worse than vague — the server lists
      // collapsed duplicates after the absences, so truncation hides them
      // first and the slice reads as all-absent precisely when it isn't.
      // `marked === 0` can't come from the cap (it truncates to 200, never 0):
      // it means the state predates the identities, which one re-sync fixes —
      // and a record that predates them predates collapsed duplicates and
      // `not_shared` too, so that arm alone can still say plainly that they
      // aren't in Plex.
      return {
        label:
          marked === 0
            ? `${state.missing} not in Plex; re-sync to see which`
            : `${state.missing} not on the Plex copy; first ${marked} marked`,
        tone: "warning",
      };
    }
    case "empty":
      return emptyStatus(state);
    case "failed":
      return { label: state.error ?? "Failed", tone: "destructive" };
    default:
      return { label: notSyncedLabel, tone: "muted" };
  }
}

/**
 * Render a sync status with a leading concept icon + semantic color. The text
 * label is always present (the color/icon are emphasis, not the only signal).
 *
 * Presentational: the `StatusLine` component lives here (alongside the status
 * computation it renders) so the playlists list and the playlist detail share
 * the same badge markup. `label` stays the non-color carrier of meaning — it is
 * what gets queried on the list rows; the icon and tone are only emphasis.
 */
/** Tone → (icon, text color class) for the badge surface: one lookup per
 * tone instead of a chain of tone tests in the render. */
const TONE_PRESENTATION: Record<
  StatusTone,
  { icon: typeof Success | null; colorClass: string }
> = {
  success: { icon: Success, colorClass: "text-success" },
  warning: { icon: Warning, colorClass: "text-warning" },
  destructive: { icon: ErrorIcon, colorClass: "text-destructive" },
  muted: { icon: null, colorClass: "text-muted-foreground" },
};

export function StatusLine({ status }: Readonly<{ status: SyncStatus }>) {
  const { label, tone } = status;
  const { icon: Icon, colorClass } = TONE_PRESENTATION[tone];
  return (
    // `items-start`, with the icon centred in a box one line tall (`h-lh`):
    // a long label wraps (an account name at 375px), and `items-center` would
    // sit the icon on the middle line of three. `lh` is the inherited line
    // height, so this holds at every text size the line is rendered in.
    <span className={`inline-flex items-start gap-1 ${colorClass}`}>
      {Icon ? (
        <span className="flex h-lh shrink-0 items-center">
          <Icon className="size-3.5 shrink-0" aria-hidden="true" />
        </span>
      ) : null}
      {label}
    </span>
  );
}

/** Severity order for aggregating several targets into one row badge. A bad
 * target always outranks a good one, so a failed/out-of-date fan-out target
 * can never be hidden behind the admin's healthy copy. */
const TONE_RANK: Record<StatusTone, number> = {
  muted: 0,
  success: 1,
  warning: 2,
  destructive: 3,
};

/** The one whole-playlist badge the list row shows, aggregated across every
 * Plex target. Reads each target on the "summary" wire, since this is the list.
 *
 * Returns `undefined` when the playlist has NO Plex state at all (no targets),
 * so a never-synced playlist stays a quiet row — a muted "Not synced" on every
 * quiet row would be noise, and a bad target is what actually needs surfacing.
 *
 * The rule is severity-first: the worst target always wins the badge
 * (destructive > warning > success > muted). A single target — the owner
 * alone, or one shared account when the owner is unticked — reads as exactly
 * that target's status: one clean badge. A lone failure is named by its own
 * error text rather than buried, and so is a lone warning on the copy that
 * speaks for the playlist: the TICKED owner's ("Out of date; re-sync", …), or
 * the only copy there is. A warning on any other account is counted ("1 account
 * needs attention"): beside other copies, its words describe that account's
 * copy, not the playlist. SEVERAL problem targets get the same neutral
 * "N accounts …" phrase, since their labels (and, for partial, their exact
 * misses) differ per target.
 *
 * `mode` is the wire the states came off (see `SyncStatusMode`); the list
 * reads the summary, the detail page's post-sync announcement the detail.
 *
 * Trade-off: for multi-target rows we deliberately do NOT try to stitch
 * target-specific wording (e.g. per-target partial counts) into one line — the
 * detail is reachable one click away and per-target labels would not compose
 * honestly. The invariant we keep is that trouble is never quieter than the
 * owner's copy and the badge tone always reflects the worst target. */
export function playlistSyncStatus(
  playlist: PlexPlaylistView,
  mode: SyncStatusMode = "summary",
): SyncStatus | undefined {
  const entries = Object.entries(playlist.plex ?? {});
  if (entries.length === 0) {
    return undefined;
  }

  const per = entries.map(([, state]) => syncStatus(state, playlist, "Not synced", mode));
  const worst = per.reduce(
    (a, b) => (TONE_RANK[b.tone] > TONE_RANK[a.tone] ? b : a),
    per[0],
  );

  // Only "nothing to sync" / "not synced" — quiet tier; surface the first.
  if (TONE_RANK[worst.tone] === 0) {
    return per[0];
  }
  if (TONE_RANK[worst.tone] === 3) {
    // At least one failed. A single failure shows its real error text; several
    // failures do not share one, so count them instead of guessing a message.
    const failed = per.filter((s) => s.tone === "destructive");
    return failed.length === 1
      ? failed[0]
      : { label: `Sync failed on ${failed.length} accounts`, tone: "destructive" };
  }
  if (TONE_RANK[worst.tone] === 2) {
    // No failure; out-of-date / partial / unmatched copies are the problem.
    // A lone warning keeps its own words only on the copy that speaks for the
    // playlist: the ticked owner's, or the only copy there is. Beside other
    // copies, another account's outcome ("None shared…" on a label-restricted
    // account) read word for word would claim it for the playlist while the
    // rest synced. Those are counted instead. Beside other copies, an unticked
    // owner's copy is on its way out at the next sync, so it is counted too.
    const warned = per.flatMap((s, i) => (s.tone === "warning" ? [i] : []));
    const speaksForPlaylist = (key: string) =>
      entries.length === 1 || (key === "admin" && playlist.sync_to_owner !== false);
    if (warned.length === 1 && speaksForPlaylist(entries[warned[0]][0])) {
      return per[warned[0]];
    }
    return {
      label: `${warned.length} ${plural(warned.length, "account needs", "accounts need")} attention`,
      tone: "warning",
    };
  }
  // Worst is "Synced" (everything at or below it: a healthy admin copy, maybe
  // a quiet "nothing to send" fan-out) — the good news stands.
  return { label: "Synced", tone: "success" };
}
