import {
  type YoutubeMusicAlbumTrack,
  type YubalLive,
  useYoutubeMusicAlbumTracks,
} from "@/api/useYubal";
import {
  type AppIcon,
  Error as ErrorIcon,
  Expand,
  Folder,
  Spinner,
  Success,
  UpNext,
} from "@/components/icons";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDuration, formatTotalDuration, plural, SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import { type TrackMark, trackMarks } from "@/pages/find/downloadTracks";
import { ExplicitBadge } from "@/pages/find/ExplicitBadge";

/** The line under a row that holds "Tracks" (and, beside it, a result's library
 * badge or a download's totals). It starts where the row's title starts: px-4 +
 * the 40 px cover + gap-3 = 68 px (`pl-17`), the badge line's own inset. It
 * wraps rather than overflow: at 320 px it is about 200 px wide, and "Tracks"
 * plus "Other version in library" is wider than that. Muted and `text-xs`, the
 * register of the badge beside it: the ghost button sets no colour of its own,
 * so "Tracks" takes the line's rather than a colour set on the primitive. */
export const TRACKS_LINE_CLASS =
  "text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 pr-4 pb-3 pl-17 text-xs";

/** The marks, in words: a mark is read, never told by colour alone. */
const MARK_WORDS: Record<TrackMark, string> = {
  downloaded: "Downloaded",
  already_there: "Already there",
  failed: "Failed",
  downloading: "Downloading",
  up_next: "Up next",
};

/** The marks as glyphs, for a phone's panel (owner, 2026-12-10): five SHAPES,
 * so none is told by colour alone. Check and cross are the app's status pair
 * (Success, Error) and the spinner its one spinner; "Already there" is a
 * folder (the file was already in yubal's folder); "Up next" is an hourglass
 * (owner, 2026-12-11: the clock is the app's duration icon and sat right
 * beside the track's length). */
const MARK_GLYPHS: Record<TrackMark, AppIcon> = {
  downloaded: Success,
  already_there: Folder,
  failed: ErrorIcon,
  downloading: Spinner,
  up_next: UpNext,
};

/** Marks for an album download: `live` as the last poll left it (null when
 * its log could not be read), whether yubal is finishing (`importing`: nothing
 * is "Up next" then), and whether it has completed the download (`finished`:
 * only "Failed" stays, see `trackMarks`). Absent, the list has no marks at
 * all: a search result, or a download yubal failed or cancelled. */
export type LiveMarks = Readonly<{ live: YubalLive | null; importing: boolean; finished: boolean }>;

/**
 * The disclosure that opens an album's track list. A small text button under
 * the row rather than a control beside Add: at 320 px the title line is about
 * 105 px with Add inline, and this takes none of it.
 *
 * Its text lines up with the title above it: ghost `xs` pads a button with an
 * icon by `px-1.5`, and `-ml-1.5` moves the box, not the primitive's padding,
 * so the hover fill still has room around the word. The caret is sized up from
 * `xs`'s 12 px for the reason JobProgress's View glyph is (owner, 2026-09-20).
 * The name says which album, so tabbing row to row never hears "Tracks" twice
 * for two different albums; it starts with the visible word.
 */
export function AlbumTracksButton({
  albumTitle,
  open,
  controls,
  onToggle,
}: Readonly<{ albumTitle: string; open: boolean; controls: string; onToggle: () => void }>) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="xs"
      aria-expanded={open}
      aria-controls={controls}
      aria-label={`Tracks on ${albumTitle}`}
      onClick={onToggle}
      className="-ml-1.5"
    >
      Tracks
      <Expand
        aria-hidden="true"
        className={cn("size-4 transition-transform", open && "rotate-180")}
      />
    </Button>
  );
}

/**
 * The album's tracks, under the row whose button opens it. Always in the DOM
 * so the button's `aria-controls` points at something; its content mounts only
 * while open, and that is the only time the track list is read. Once read it is
 * kept for the session (see `useYoutubeMusicAlbumTracks`), so reopening shows
 * it at once and asks nothing.
 *
 * Once the list is read, nothing in here is a live region: on a download the
 * row's status word is the one announcement, and the marks change every poll.
 * Only the read itself speaks: its loading line and its error line.
 */
export function AlbumTracksPanel({
  id,
  open,
  playlistId,
  marks,
}: Readonly<{ id: string; open: boolean; playlistId: string; marks?: LiveMarks }>) {
  return (
    <div id={id} hidden={!open}>
      {open && <TrackList playlistId={playlistId} marks={marks} />}
    </div>
  );
}

/** The panel's own box. A container, because whether a mark is a glyph or a
 * word is a question about the panel, not the viewport (the Downloads column is
 * 24rem at xl and full width below it; see `MarkSlot`). Measured: the panel's
 * content is 350 px in that column and the page width less 82 px on a phone. */
const PANEL_CLASS = "@container/tracks px-4 pb-3";
/** The number column is the cover's 40 px at every width, so a track's title
 * starts where the album's does (owner, 2026-12-11: line up everywhere; until
 * then a phone's column was 24 px and its titles sat 16 px to the left). */
const NUMBER_CLASS = "text-muted-foreground min-w-10 shrink-0 text-right tabular-nums";
/** The summary line starts under the titles: the number column + gap-3. */
const UNDER_TITLES_CLASS = "pl-13";

function TrackList({ playlistId, marks }: Readonly<{ playlistId: string; marks?: LiveMarks }>) {
  const query = useYoutubeMusicAlbumTracks(playlistId);

  if (query.isPending) {
    return (
      <PageSkeleton announce="Loading tracks…">
        <div className={PANEL_CLASS}>
          <TrackBones />
        </div>
      </PageSkeleton>
    );
  }
  if (query.isError) {
    return (
      <div className="px-4 pb-3">
        <ErrorState
          variant="inline"
          message={query.error.message}
          onRetry={() => void query.refetch()}
        />
      </div>
    );
  }

  const { tracks, artists, duration_seconds: total } = query.data;
  if (tracks.length === 0) {
    // The closing line's place and size: the panel's box round the line, as
    // when there is a list.
    return (
      <div className={PANEL_CLASS}>
        <p className={cn(UNDER_TITLES_CLASS, "text-muted-foreground text-xs")}>
          YouTube Music lists no tracks.
        </p>
      </div>
    );
  }

  const albumArtists = artists.join(", ");
  const rowMarks =
    marks === undefined
      ? null
      : trackMarks(tracks, marks.live, { importing: marks.importing, finished: marks.finished });
  // A finished list gets no more marks, so a row without one takes no slot and
  // its title keeps the full width (see `TrackRow`).
  const unmarked = marks?.finished ? undefined : null;
  const summary = [
    `${tracks.length} ${plural(tracks.length, "track")}`,
    total === null ? null : formatTotalDuration(total),
  ]
    .filter((part): part is string => part !== null)
    .join(SEGMENT_SEP);

  return (
    <div className={PANEL_CLASS}>
      <ol className="flex flex-col">
        {tracks.map((track, i) => (
          <TrackRow
            // An album's tracks never reorder, and two can share a title.
            key={`${track.title}-${i}`}
            track={track}
            albumArtists={albumArtists}
            mark={rowMarks === null ? undefined : (rowMarks[i] ?? unmarked)}
          />
        ))}
      </ol>
      <p className={cn(UNDER_TITLES_CLASS, "text-muted-foreground pt-1 text-xs tabular-nums")}>
        {summary}
      </p>
    </div>
  );
}

/**
 * One track: number, title, length, and the track's own artists only when they
 * are not the album's. A track YouTube Music greys out has a muted title and no
 * number (YouTube Music gives it none), and says "Unavailable" on the second
 * line, before its own artists, so its title keeps the width any other gets.
 *
 * A row is one `text-sm` line (20 px) round `py-1`, 28 px, with or without a
 * mark or the Explicit badge; a second line ("Unavailable", the track's own
 * artists) adds its 16 px.
 *
 * `mark` is `undefined` when the row has no mark slot, and `null` for a track
 * with no mark in a list yubal is working on: its slot is still there (see
 * `MarkSlot`), so a mark arriving on a poll moves no title, no length and no
 * row under it. A finished list gets no more marks, so there only a marked
 * row has a slot.
 */
function TrackRow({
  track,
  albumArtists,
  mark,
}: Readonly<{
  track: YoutubeMusicAlbumTrack;
  albumArtists: string;
  mark: TrackMark | null | undefined;
}>) {
  const trackArtists = track.artists.join(", ");
  const showArtists = trackArtists !== "" && trackArtists !== albumArtists;
  const secondLine = [track.available ? null : "Unavailable", showArtists ? trackArtists : null]
    .filter((part): part is string => part !== null)
    .join(SEGMENT_SEP);
  return (
    <li className="flex min-w-0 items-baseline gap-3 py-1 text-sm">
      <span className={NUMBER_CLASS}>{track.number ?? "-"}</span>
      <span className="flex min-w-0 flex-1 flex-col">
        {/* h-5: the line's own height, so the 22 px Explicit badge overhangs
            it by a pixel each side, into the row's padding, rather than
            making its row 2 px taller than the others. */}
        <span className="flex h-5 min-w-0 items-center gap-2">
          <span
            className={cn("min-w-0 truncate", !track.available && "text-muted-foreground")}
            title={track.title}
          >
            {track.title}
          </span>
          {track.explicit && (
            <span className="flex shrink-0 items-center">
              <ExplicitBadge />
            </span>
          )}
        </span>
        {secondLine !== "" && (
          <span className="text-muted-foreground truncate text-xs" title={secondLine}>
            {secondLine}
          </span>
        )}
      </span>
      {mark !== undefined && <MarkSlot mark={mark} />}
      <span className="text-muted-foreground min-w-10 shrink-0 text-right tabular-nums">
        {formatDuration(track.duration_seconds)}
      </span>
    </li>
  );
}

/**
 * A track's mark, in a slot every row has while yubal works on the list, so a
 * mark arriving on a poll moves no title, no length and no row. On a finished
 * list only a marked row has one. Not a live region.
 *
 * Below 21rem (336 px) of panel, the mark is a 16 px glyph (owner,
 * 2026-12-11: phones up to about 415 px wide; first ruled 2026-12-10 for below
 * about 345 px, but the 80 px word slot left a 360 px phone's titles 98 px).
 * Its word stays as the slot's accessible text (`sr-only`) and as the glyph's
 * tooltip. From 21rem up, the word shows and the glyph is gone. Both halves
 * are in the DOM at every width; the container query only decides which one is
 * seen. Measured: the panel's content box is the page width less 82 px (main's
 * px-6, the list's border, the panel's px-4), so a phone at 417 px has 335 px
 * (glyphs) and at 418 px 336 (words); the Downloads column's 350 px is words.
 * A desktop window with a 15 px scrollbar switches 15 px of window later.
 *
 * The glyph form has no text, so no baseline: the slot is one `text-sm` line
 * (20 px) tall, top-aligned, with the glyph centred in it. The word form goes
 * back to the row's baseline, as the title and the length are, and has no
 * fixed height: an EMPTY flex item takes its baseline from its bottom edge, so
 * an empty 20 px slot on the baseline stood its whole height above it and made
 * its row 33 px. At its own height an empty slot is nothing tall, and a word is
 * its own 16 px line on the title's baseline: 28 px rows either way (measured
 * in Chromium, 2026-12-11).
 *
 * A poll re-renders the row, not the glyph: the same mark keeps the same
 * element, so the spinner turns on without restarting. It spins with the app's
 * own `animate-spin`, which the global reduced-motion rule (styles.css) stops.
 */
function MarkSlot({ mark }: Readonly<{ mark: TrackMark | null }>) {
  const Glyph = mark === null ? null : MARK_GLYPHS[mark];
  return (
    <span
      data-slot="track-mark"
      className={cn(
        "flex h-5 w-4 shrink-0 items-center self-start text-xs",
        "@min-[21rem]/tracks:h-auto @min-[21rem]/tracks:w-20 @min-[21rem]/tracks:self-baseline",
        mark === "downloading" && "text-foreground font-medium",
        mark === "failed" && "text-destructive",
        mark !== "downloading" && mark !== "failed" && "text-muted-foreground",
      )}
    >
      {mark !== null && Glyph !== null && (
        <>
          <span
            aria-hidden="true"
            title={MARK_WORDS[mark]}
            className="flex @min-[21rem]/tracks:hidden"
          >
            <Glyph className={cn("size-4", mark === "downloading" && "animate-spin")} />
          </span>
          <span className="sr-only @min-[21rem]/tracks:not-sr-only">{MARK_WORDS[mark]}</span>
        </>
      )}
    </span>
  );
}

/** Three bones in a track row's shape (a 28 px row: `py-1` round a 20 px line). */
function TrackBones() {
  return (
    <div className="flex flex-col">
      {Array.from({ length: 3 }, (_, i) => (
        <div key={i} className="flex h-7 items-center gap-3">
          <span className={NUMBER_CLASS}>
            <Skeleton className="ml-auto size-3" />
          </span>
          <Skeleton className="h-3 w-1/2" />
          <Skeleton className="ml-auto h-3 w-8 shrink-0" />
        </div>
      ))}
    </div>
  );
}
