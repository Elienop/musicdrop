import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";

import type { AlbumDetail, Track } from "@/api/useAlbum";
import { AlbumNotFoundError, useAlbum } from "@/api/useAlbum";
import { useStartAlbumLyricsFetch } from "@/api/useAlbumLyrics";
import { useLyricsBackfillStatus, useStopLyricsBackfill } from "@/api/useLyricsBackfill";
import { useAlbumMissing, type MissingReleaseTrack } from "@/api/useAlbumMissing";
import { useMarkInstrumental, type InstrumentalMarkRequest } from "@/api/useMarkInstrumental";
import { formatDuration } from "@/lib/format";
import { useDeferredH1Focus } from "@/lib/useDeferredH1Focus";
import { buildDiscGroups, type DiscGroup } from "@/pages/albums/missingTracks";
import { albumOriginFromState, BackLink } from "@/components/albums/album-grid";
import { ReleaseInfo } from "@/components/albums/ReleaseInfo";
import {
  Cover as CoverIcon,
  Edit as EditIcon,
  Info,
  Lyrics as LyricsIcon,
  MusicFallback,
  Spinner,
} from "@/components/icons";
import { AddToPlaylistMenu } from "@/components/playlists/AddToPlaylistMenu";
import { ReorganizeControl } from "@/components/reorganize/ReorganizeControl";
import { BreakablePath } from "@/components/system/BreakablePath";
import { CoverArt } from "@/components/system/CoverArt";
import { IconAction } from "@/components/system/IconAction";
import { SectionLabel } from "@/components/system/SectionLabel";
import { STACKED_HEAD, STACKED_SUBGRID } from "@/components/system/stackedTable";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { AlbumEditPanel } from "@/pages/albums/AlbumEditPanel";
import { CoverEditPanel } from "@/pages/albums/CoverEditPanel";
import { DeleteAlbumAction } from "@/pages/albums/DeleteAlbumAction";
import {
  AlbumInstrumentalMenu,
  MarkError,
  TrackInstrumentalMenu,
} from "@/pages/albums/InstrumentalMenus";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";

// Below 28rem of row, the number and the title keep the first line and Format,
// Length, Lyrics and Add to playlist take a second one under the title (the
// shared part, and why it is a grid, is in stackedTable.ts). Five tracks: #,
// then one per second-line cell, so those line up down the list too; the title
// spans all four. The last one is a plain `1fr`, not `minmax(0,1fr)`: its
// minimum is then the Add button, so on a tight row a long format name wraps
// instead of pushing the button past the edge.
const STACKED_TABLE =
  "@max-[28rem]/tracks:grid @max-[28rem]/tracks:grid-cols-[auto_auto_auto_auto_1fr]";
const STACKED_ROW = cn(STACKED_SUBGRID, "@max-[28rem]/tracks:items-center");
const STACKED_TITLE = "@max-[28rem]/tracks:col-[2/-1]";
// At every width: a badge that does not fit beside its title drops under it
// instead of narrowing it, which would break a short title inside a word.
const TITLE_LINE = "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1";
// The second-line cells name their row AND their column: a cell with only its
// row set is placed before the others and would land under the number. The
// title cell's bottom padding is the gap above them.
const STACKED_LINE_2 = "@max-[28rem]/tracks:row-start-2 @max-[28rem]/tracks:pt-0";
const STACKED_FORMAT = cn(
  STACKED_LINE_2,
  "@max-[28rem]/tracks:col-start-2 @max-[28rem]/tracks:whitespace-normal",
);
const STACKED_LENGTH = cn(STACKED_LINE_2, "@max-[28rem]/tracks:col-start-3");
// 64px, the wide table's `w-16`, is the cell with its widest menu button in it
// (48px with the lyrics icon, and the cell's padding), held on every row so the
// column keeps its width whichever buttons a mark or a fetch leaves.
const STACKED_LYRICS = cn(
  STACKED_LINE_2,
  "@max-[28rem]/tracks:col-start-4 @max-[28rem]/tracks:min-w-16",
);
const STACKED_ADD = cn(
  STACKED_LINE_2,
  "@max-[28rem]/tracks:col-start-5 @max-[28rem]/tracks:text-right",
);
// Read, not seen: the second line's values speak for themselves, so its column
// headers and the "-" of an empty cell are hidden from sight. Both are then out
// of flow and do not widen their column.
const STACKED_UNSEEN = "@max-[28rem]/tracks:sr-only";

export function AlbumDetailPage() {
  const { albumId } = useParams<{ albumId: string }>();
  const id = Number(albumId);
  // A non-numeric id (e.g. /albums/abc) would make the backend return 422, not
  // 404 — which falls through to the generic error + retry loop. Treat it as
  // not-found up front and skip the doomed fetch entirely.
  const validId = Number.isInteger(id);
  const { data, isPending, isError, error, refetch } = useAlbum(id, {
    enabled: validId,
  });
  // Cold-load focus repair: the skeleton has no h1, so RouteAnnouncer no-ops
  // on a first visit — focus the h1 once the loaded header has rendered.
  useDeferredH1Focus(!isPending && !isError);

  if (!validId) {
    return <NotFoundState />;
  }

  if (isPending) {
    return <DetailSkeleton />;
  }

  if (isError) {
    if (error instanceof AlbumNotFoundError) {
      return <NotFoundState />;
    }
    return <LoadErrorState onRetry={() => void refetch()} />;
  }

  // Keyed by album: the next one is often cached already, and the view would
  // otherwise stay mounted and keep this one's open panels, errors and pending
  // requests.
  return <AlbumDetailView key={data.id} album={data} />;
}

/** Links the h1 to the outside-library notice above it. One per page, so a
 * constant is enough (the shape at ImportPage.tsx:338). */
const OUTSIDE_NOTICE_ID = "album-outside-library";

function AlbumDetailView({ album }: Readonly<{ album: AlbumDetail }>) {
  const missingQuery = useAlbumMissing(album.id, album.mb_albumid);
  const report = missingQuery.data;
  const missingTracks: MissingReleaseTrack[] =
    report?.status === "ok" ? report.missing : [];
  const discs: DiscGroup[] = buildDiscGroups(album.tracks, missingTracks);
  const multiDisc = discs.length > 1;

  const withLyrics = album.tracks.filter((t) => t.has_lyrics).length;
  // Instrumental is an answer, not a gap: no fetch re-searches one, so it leaves
  // the to-do count (the Settings coverage line makes the same split). Counted
  // by filter rather than subtraction so the three buckets always sum to the
  // tracklist even if a track ever arrives flagged both ways.
  const instrumental = album.tracks.filter(
    (t) => t.instrumental && !t.has_lyrics,
  ).length;
  const missingLyrics = album.tracks.filter(
    (t) => !t.has_lyrics && !t.instrumental,
  ).length;

  // One mutation for the whole page, so a mark in flight holds back every other.
  const mark = useMarkInstrumental(album.id);
  // Focus goes back to the menu's button by itself. When the answer shows the
  // track has lyrics text after all, that button is gone and focus is on <body>:
  // put it on the cell (or the status line) the mark was sent from. While the
  // button is still there, focus is left alone. Keyed on the album, not on the mutation:
  // the mutation's own render can come first, with the button still there.
  const markedFrom = useRef<HTMLElement | null>(null);
  const sendMark: SendMark = (request, from) => {
    markedFrom.current = from;
    mark.mutate(request, {
      // Nothing changed on screen, so there is no focus to repair, now or on a
      // later refetch.
      onError: () => {
        markedFrom.current = null;
      },
    });
  };
  useEffect(() => {
    const from = markedFrom.current;
    markedFrom.current = null;
    if (
      from &&
      document.activeElement === document.body &&
      !from.querySelector("[aria-haspopup=menu]")
    ) {
      from.focus({ preventScroll: true });
    }
  }, [album]);
  // Which control's mark failed: its track ids, null for the album-wide menu,
  // undefined when the last mark did not fail.
  const failedIds = mark.isError ? mark.variables.track_ids : undefined;

  const [editing, setEditing] = useState(false);
  const [editingCover, setEditingCover] = useState(false);
  const [coverVersion, setCoverVersion] = useState(0);

  // Full-size on purpose (no ?size=thumb): this is the ONE hero cover on the
  // page, rendered at up to 384 CSS px (the w-96 rail) — a 320px thumb there
  // is a visible quality regression for zero byte-count benefit at that
  // single-image scale. ?v= forces the rail <img> to re-request after a cover
  // install — a mounted image with an unchanged src won't refetch even though
  // /cover now revalidates (ETag) instead of long-caching.
  const versionSuffix = coverVersion ? `?v=${coverVersion}` : "";
  const coverSrc = `/api/albums/${album.id}/cover${versionSuffix}`;

  // Spec §4 disclosure pattern: opening an inline panel moves focus into it so
  // keyboard/SR users land on what just appeared. Closing from INSIDE the
  // panel (Cancel/Done unmount the focused button) returns focus to the
  // toggle; closing via the toggle leaves focus where it already is.
  const editPanelRef = useRef<HTMLDivElement>(null);
  const coverPanelRef = useRef<HTMLDivElement>(null);
  const editToggleRef = useRef<HTMLButtonElement>(null);
  const coverToggleRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (editing) editPanelRef.current?.focus();
  }, [editing]);
  useEffect(() => {
    if (editingCover) coverPanelRef.current?.focus();
  }, [editingCover]);
  const closeEditPanel = () => {
    setEditing(false);
    editToggleRef.current?.focus();
  };
  const closeCoverPanel = () => {
    setEditingCover(false);
    coverToggleRef.current?.focus();
  };

  const backOrigin = albumOriginFromState(useLocation().state);

  return (
    <article
      className="flex flex-col gap-8"
      aria-labelledby="album-detail-title"
    >
      {/* Up-link: back to where the album was opened from (Browse with its
          filters, Search) when known, else UP the spine to the artist. */}
      {backOrigin ? (
        <BackLink to={backOrigin.to} label={backOrigin.label} />
      ) : (
        <BackLink
          to={`/artists/${encodeURIComponent(album.album_artist)}`}
          label={album.album_artist}
        />
      )}

      {/* Above the rail: the tracklist column stacks BELOW the whole cover
          panel on a phone, which would put this after the artwork. */}
      {album.outside_library !== null && (
        <OutsideLibraryNotice outside={album.outside_library} />
      )}

      {/* Rail layout (the artist-page idiom): the left side is dedicated to
          the cover — kept SQUARE and uncropped (covers are complete artworks,
          unlike portraits), dissolving into the page through the shared eased
          fade — with title/artist/meta and stacked actions below; the
          tracklist fills the right column. */}
      <div className="flex flex-col gap-8 lg:flex-row lg:items-start">
        {/* `max-w-full` pairs with `shrink-0`, which would otherwise hold the
            rail at 384px inside a 320px viewport and scroll the document — the
            skeleton below has carried it all along. */}
        <aside className="w-96 max-w-full shrink-0 max-lg:mx-auto lg:sticky lg:top-20">
          {/* The rail is ONE bordered unit (Koito card treatment): the
              hairline wraps cover + title + stats + divider + actions
              together. The fade dissolves into the panel interior (page
              color), so the melt survives inside the frame. */}
          <div className="border-border overflow-hidden rounded-xl border pb-3">
          <div className="relative">
            <CoverArt
              src={coverSrc}
              assetKey={`album:${album.id}`}
              className="aspect-square w-full"
            />
            <div
              aria-hidden="true"
              className="fade-bottom-to-base absolute inset-0"
            />
          </div>
          {/* Text + actions anchor to the card's LEFT edge (consistent regardless
              of how wide the name renders) with a small inset as a breather;
              the separator/icon row left-aligns on the same edge. */}
          <div className="flex flex-col px-4">
          <div className="flex flex-col items-start gap-4 pt-4 pb-2 text-left">
            <div className="flex flex-col items-start gap-1">
              {/* THE page h1 — detail pages own their h1 directly (PageHeader's
                  shape doesn't fit the rail); tabIndex -1 keeps RouteAnnouncer's
                  focus contract. */}
              <h1
                id="album-detail-title"
                tabIndex={-1}
                // Route focus lands here, AFTER the notice above, so describe
                // the h1 with it while it renders — otherwise the only way to
                // meet it is to read backwards.
                aria-describedby={
                  album.outside_library === null ? undefined : OUTSIDE_NOTICE_ID
                }
                className="font-display text-display font-semibold tracking-tight break-words"
              >
                {album.title}
              </h1>
              {/* The artist name navigates UP the spine — names are links.
                  The BackLink above keeps origin threading (Browse/Search),
                  which a name link can't replace. */}
              <Link
                to={`/artists/${encodeURIComponent(album.album_artist)}`}
                className="focus-ring text-muted-foreground hover:text-foreground rounded-sm text-lg hover:underline"
              >
                {album.album_artist}
              </Link>
            </div>
            {/* Koito-style stat stack: each fact on its own line, plain
                text — no badge chrome. */}
            <div className="text-muted-foreground flex flex-col gap-1 text-sm">
              {album.year !== null && <span>{album.year}</span>}
              <span>
                {album.track_count} {album.track_count === 1 ? "track" : "tracks"}
              </span>
              {album.genre && <span>{album.genre}</span>}
              {album.release && <ReleaseInfo release={album.release} />}
            </div>
          </div>
          {/* Maintenance actions — the Koito idiom: one centered row of large
              icon actions, each named by tooltip + aria-label. Reorganize's
              transient preview/confirm UI expands below the row, which is why
              the row itself is rendered BY the control (railActions slot). */}
          <div className="mt-2">
            <ReorganizeControl
              scope={{ scope: "album", albumId: album.id }}
              variant="rail"
              railActions={
                <>
                  <IconAction
                    ref={editToggleRef}
                    label="Edit album"
                    onClick={() => setEditing((v) => !v)}
                    aria-expanded={editing}
                    aria-controls="album-edit-panel"
                  >
                    <EditIcon weight="thin" className="size-10" aria-hidden="true" />
                  </IconAction>
                  <IconAction
                    ref={coverToggleRef}
                    label="Edit cover"
                    onClick={() => setEditingCover((v) => !v)}
                    aria-expanded={editingCover}
                    aria-controls="album-cover-panel"
                  >
                    <CoverIcon weight="thin" className="size-10" aria-hidden="true" />
                  </IconAction>
                  <AddToPlaylistMenu
                    trackIds={album.tracks.map((t) => t.id)}
                    label="Add album to playlist"
                    large
                  />
                  <DeleteAlbumAction album={album} />
                </>
              }
            />
          </div>
          </div>
          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col gap-6">
          {editing && (
            <div
              id="album-edit-panel"
              ref={editPanelRef}
              tabIndex={-1}
              className="outline-none"
            >
              <AlbumEditPanel album={album} onClose={closeEditPanel} />
            </div>
          )}

          {editingCover && (
            <div
              id="album-cover-panel"
              ref={coverPanelRef}
              tabIndex={-1}
              className="outline-none"
            >
              <CoverEditPanel
                albumId={album.id}
                onInstalled={() => setCoverVersion((v) => v + 1)}
                onClose={closeCoverPanel}
              />
            </div>
          )}

          {/* The edit panel carries its own editable row per track, so while
              it's open the read-only tracklist below would double the page —
              hide it until the panel closes (an Apply refetches the album, so
              the list comes back current). */}
          {!editing && (
            <section aria-label="Tracklist" className="flex flex-col gap-3">
              <SectionLabel>Tracks</SectionLabel>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <TracklistStatus query={missingQuery} report={report} />
            <LyricsStatus
              albumId={album.id}
              total={album.tracks.length}
              withLyrics={withLyrics}
              instrumental={instrumental}
              missing={missingLyrics}
              marking={mark.isPending}
              markError={failedIds === null ? mark.error : null}
              onMark={sendMark}
            />
          </div>
          <div className="@container/tracks">
            <Table className={STACKED_TABLE}>
              <TableHeader className={STACKED_SUBGRID}>
                <TableRow className={STACKED_SUBGRID}>
                  <TableHead className={cn("w-12 pr-4 text-right @max-[28rem]/tracks:w-auto", STACKED_HEAD)}>
                    #
                  </TableHead>
                  <TableHead className={cn(STACKED_TITLE, STACKED_HEAD)}>Title</TableHead>
                  <TableHead className={cn("w-16", STACKED_UNSEEN)}>Format</TableHead>
                  <TableHead className={cn("w-20 text-right", STACKED_UNSEEN)}>Length</TableHead>
                  <TableHead className={cn("w-16 text-center", STACKED_UNSEEN)}>Lyrics</TableHead>
                  <TableHead className={cn("w-12 text-center", STACKED_UNSEEN)}>
                    <span className="sr-only">Add to playlist</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              {/* One <tbody> per disc, disc header INCLUDED: scope="rowgroup"
                  scopes the header to the rest of ITS row group, so the header
                  row must share the tbody with the tracks it introduces. */}
              {discs.map((group) => (
                <TableBody key={group.disc} className={STACKED_SUBGRID}>
                  {multiDisc && group.disc > 0 && (
                    <TableRow className={cn(STACKED_SUBGRID, "hover:bg-transparent")}>
                      <TableHead
                        scope="rowgroup"
                        colSpan={6}
                        className="text-muted-foreground h-auto pt-6 text-xs font-medium tracking-wide uppercase @max-[28rem]/tracks:col-span-full"
                      >
                        Disc {group.disc}
                      </TableHead>
                    </TableRow>
                  )}
                  {group.rows.map((row) =>
                    row.kind === "present" ? (
                      <TrackRow
                        key={`p-${row.track.id}`}
                        track={row.track}
                        albumArtist={album.album_artist}
                        marking={mark.isPending}
                        markError={failedIds?.includes(row.track.id) ? mark.error : null}
                        onMark={sendMark}
                      />
                    ) : (
                      <MissingTrackRow key={`m-${row.track.index}-${row.track.mb_trackid ?? ""}`} track={row.track} />
                    ),
                  )}
                </TableBody>
              ))}
            </Table>
          </div>
            </section>
          )}
        </div>
      </div>
    </article>
  );
}

/** Where some of the album's files are, when the backend reports a folder
 * outside the library. Not `StatusBanner`: that primitive maps every tone to a
 * live-region role, and this text is present at load and never changes. The
 * remedy is shown only where the server says that one folder holds every track
 * — re-adding a folder that holds only part of the album sweeps the rest to
 * Trash — so the client makes no judgement of its own. */
function OutsideLibraryNotice({
  outside,
}: Readonly<{ outside: NonNullable<AlbumDetail["outside_library"]> }>) {
  return (
    <p
      id={OUTSIDE_NOTICE_ID}
      className="text-muted-foreground flex items-start gap-2 rounded-xl border p-3 text-sm"
    >
      <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      {/* The path needs both classes: `min-w-0` lowers this flex item's
       * min-content floor, `break-words` splits the one component too long for
       * a line (SettingsTrashPage's RestoreOutlook has the 320px numbers). */}
      <span className="min-w-0">
        Some files are in{" "}
        <span className="text-foreground font-mono break-words">
          <BreakablePath path={outside.folder} />
        </span>
        , outside your library folder.
        {outside.holds_every_track &&
          " If an import stopped part-way, add that folder again."}
      </span>
    </p>
  );
}

/** Send a mark. `from` is where focus goes if the control is gone afterwards. */
type SendMark = (request: InstrumentalMarkRequest, from: HTMLElement | null) => void;

function TrackRow({
  track,
  albumArtist,
  marking,
  markError,
  onMark,
}: Readonly<{
  track: Track;
  albumArtist: string;
  marking: boolean;
  /** Why this track's own mark failed, else null. */
  markError: Error | null;
  onMark: SendMark;
}> ) {
  const lyricsCell = useRef<HTMLTableCellElement>(null);
  const showArtist = track.artist !== albumArtist;
  // Real lyrics beat a stale flag (the backend resolves the same way), so a
  // track that has both is simply a track with lyrics.
  const instrumental = track.instrumental && !track.has_lyrics;
  const iconInButton = (
    <LyricsIcon className="text-foreground inline size-4" aria-hidden="true" />
  );
  return (
    <TableRow className={STACKED_ROW}>
      <TableCell className="text-muted-foreground pr-4 text-right tabular-nums">
        {/* Untagged track number comes through as 0 — show a hyphen instead,
            matching the duration fallback. */}
        {track.track || "-"}
      </TableCell>
      <TableCell className={STACKED_TITLE}>
        <div className={TITLE_LINE}>
          <div className="flex min-w-0 flex-col">
            {/* Wraps rather than truncates: `truncate` cannot narrow an
                auto-layout table column, so a long title made the table scroll
                sideways (the playlist page's rows do the same). */}
            <span className="whitespace-normal wrap-anywhere">{track.title}</span>
            {showArtist && (
              <span className="text-muted-foreground text-sm whitespace-normal wrap-anywhere">
                {track.artist}
              </span>
            )}
          </div>
          {/* The state rides beside the title (the missing-row idiom) because
              the Lyrics column is too narrow for the word, and a bare dash
              there would be indistinguishable from an unanswered gap. */}
          {instrumental && (
            <>
              {/* sr-only carries the phrase: aria-label on the Badge's generic
                  <span> is spec-ignored by some AT, so the badge is hidden from
                  the tree and the visible word stays purely visual. */}
              <span className="sr-only">Instrumental, no lyrics expected</span>
              <Badge
                variant="outline"
                aria-hidden="true"
                className="shrink-0 text-xs font-normal"
              >
                instrumental
              </Badge>
            </>
          )}
        </div>
        {/* Here and not in the Lyrics cell, which is too narrow for a sentence.
            On a phone this is the line right above that cell. */}
        <MarkError error={markError} />
      </TableCell>
      <TableCell className={cn("text-muted-foreground", STACKED_FORMAT)}>
        {track.format ?? <NoValue />}
      </TableCell>
      <TableCell className={cn("text-muted-foreground text-right tabular-nums", STACKED_LENGTH)}>
        {track.duration_seconds === null ? <NoValue /> : formatDuration(track.duration_seconds)}
      </TableCell>
      <TableCell
        ref={lyricsCell}
        tabIndex={-1}
        className={cn("focus-ring rounded-sm text-center", STACKED_LYRICS)}
      >
        {/* sr-only state text (the MissingTrackRow idiom): aria-label on a
            bare <svg>/<span> isn't reliably announced. */}
        {track.has_lyrics && !track.lyrics_file_only ? (
          <>
            {/* `mr-5`: the arrow (16px) and the gap (4px) a button would add, so
                this icon sits on the same line as the one inside a button. */}
            <LyricsIcon className="text-foreground mr-5 inline size-4" aria-hidden="true" />
            <span className="sr-only">Has lyrics</span>
          </>
        ) : (
          // One menu for all three states, so a mark and its undo keep the same
          // button, and focus with it.
          <TrackInstrumentalMenu
            track={track}
            instrumental={instrumental}
            pending={marking}
            onMark={(request) => onMark(request, lyricsCell.current)}
          >
            {track.has_lyrics ? iconInButton : <NoValue aria-hidden />}
          </TrackInstrumentalMenu>
        )}
      </TableCell>
      <TableCell className={cn("text-center", STACKED_ADD)}>
        <AddToPlaylistMenu
          trackIds={[track.id]}
          label={`Add ${track.title} to playlist`}
        />
      </TableCell>
    </TableRow>
  );
}

/** The "-" of a second-line cell with nothing to show: seen on the wide table,
 * not while stacked. A screen reader gets the same text at every width. Its
 * colour is its parent's, so in the Lyrics button it follows the hover. */
function NoValue(props: Readonly<{ "aria-hidden"?: true }>) {
  return (
    <span className={STACKED_UNSEEN} {...props}>
      -
    </span>
  );
}

function MissingTrackRow({ track }: Readonly<{ track: MissingReleaseTrack }>) {
  // Convey "missing" through a subtle row tint + italic title + a labelled
  // badge — NOT row-level opacity, which would composite the title and the
  // already-muted #/duration cells below the WCAG AA 4.5:1 floor. Every cell
  // keeps its colour at full alpha (muted-foreground already clears 4.5:1), so
  // the text stays legible while the row still reads as a gap.
  return (
    <TableRow className={cn(STACKED_ROW, "bg-muted/40 hover:bg-muted/60")}>
      <TableCell className="text-muted-foreground pr-4 text-right tabular-nums">
        {track.index || "-"}
      </TableCell>
      <TableCell className={STACKED_TITLE}>
        <div className={TITLE_LINE}>
          {/* Screen readers read the row linearly ("Nude missing 4:44"), so the
              visual greying carries no meaning on its own. Lead with a hidden
              qualifier and an aria-labelled badge so the state announces as a
              distinct phrase, not a stray word beside the title. */}
          <span className="sr-only">Not in your library: </span>
          <span className="text-muted-foreground italic whitespace-normal wrap-anywhere">
            {track.title}
          </span>
          <Badge
            variant="outline"
            aria-label="Missing from library"
            className="shrink-0 text-xs font-normal"
          >
            missing
          </Badge>
        </div>
      </TableCell>
      <TableCell aria-hidden="true" className={cn("text-muted-foreground", STACKED_FORMAT)}>
        <NoValue />
      </TableCell>
      <TableCell className={cn("text-muted-foreground text-right tabular-nums", STACKED_LENGTH)}>
        {track.duration_seconds === null ? <NoValue /> : formatDuration(track.duration_seconds)}
      </TableCell>
      <TableCell
        aria-hidden="true"
        className={cn("text-muted-foreground text-center", STACKED_LYRICS)}
      >
        <NoValue />
      </TableCell>
      {/* No add-to-playlist for a track that isn't in the library. */}
      <TableCell aria-hidden="true" className={STACKED_ADD} />
    </TableRow>
  );
}

function TracklistStatus({
  query,
  report,
}: Readonly<{
  query: ReturnType<typeof useAlbumMissing>;
  report: ReturnType<typeof useAlbumMissing>["data"];
}> ) {
  if (query.fetchStatus === "fetching" && !report) {
    return (
      <output className="text-muted-foreground text-sm block">
        {/* The source isn't known until the report lands, so stay generic here. */}
        Checking for missing tracks…
      </output>
    );
  }
  if (!report) {
    return null; // disabled (non-MB album) or transport error -> no overlay
  }
  if (report.status === "ok") {
    if (report.missing.length === 0) return null;
    return (
      <p className="text-muted-foreground text-sm">
        {report.missing.length} of {report.total} tracks missing
        {report.source ? ` · from ${report.source}` : ""}
      </p>
    );
  }
  if (report.status === "release_unavailable") {
    return (
      <p className="text-muted-foreground text-sm">
        {report.source
          ? `Couldn’t find this release on ${report.source}.`
          : "Couldn’t find this release."}
      </p>
    );
  }
  if (report.status === "fetch_failed") {
    return (
      <p className="text-muted-foreground flex items-center gap-2 text-sm">
        {report.source ? `Couldn’t reach ${report.source}.` : "Couldn’t reach the metadata source."}
        <Button variant="link" size="sm" className="h-auto p-0" onClick={() => void query.refetch()}>
          Retry
        </Button>
      </p>
    );
  }
  return null; // no_musicbrainz_id -> silent (query is usually disabled anyway)
}

function DetailSkeleton() {
  return (
    <PageSkeleton announce="Loading album…">
      <div className="flex flex-col gap-8">
        {/* Matches the BackLink button height. */}
        <Skeleton className="h-8 w-32" />
        {/* Mirrors the rail panel (bordered, square cover + text below) to
            minimize CLS against the loaded layout. */}
        <div className="border-border w-96 max-w-full shrink-0 rounded-xl border pb-3 max-lg:mx-auto">
          <Skeleton className="aspect-square w-full rounded-t-xl rounded-b-none" />
          <div className="flex flex-col gap-2 px-4 pt-4">
            <Skeleton className="h-9 w-48" />
            <Skeleton className="h-6 w-32" />
            <Skeleton className="h-5 w-40" />
          </div>
        </div>
        <Separator />
        <div className="flex flex-col gap-2">
          {/* Table header row (#, Title, Length). */}
          <div className="flex items-center gap-4 pb-2">
            <Skeleton className="h-4 w-8 shrink-0" />
            <Skeleton className="h-4 w-16" />
            <Skeleton className="ml-auto h-4 w-12 shrink-0" />
          </div>
          {/* Track rows — taller to match the two-line-capable real rows. */}
          {Array.from({ length: 8 }, (_, i) => (
            <div key={i} className="flex items-center gap-4 py-1">
              <Skeleton className="h-5 w-8 shrink-0" />
              <Skeleton className="h-5 flex-1" />
              <Skeleton className="ml-auto h-5 w-12 shrink-0" />
            </div>
          ))}
        </div>
      </div>
    </PageSkeleton>
  );
}

function NotFoundState() {
  return (
    <EmptyState
      icon={MusicFallback}
      title="Album not found"
      body="This album doesn’t exist in your library. It may have been removed."
      action={
        <Button variant="outline" size="sm" asChild>
          {/* No album data here, so the artist is unknown — fall back to the
              roster rather than guessing a parent. */}
          <Link to="/artists">Back to artists</Link>
        </Button>
      }
    />
  );
}

function LyricsStatus({
  albumId,
  total,
  withLyrics,
  instrumental,
  missing,
  marking,
  markError,
  onMark,
}: Readonly<{
  albumId: number;
  total: number;
  withLyrics: number;
  instrumental: number;
  missing: number;
  marking: boolean;
  /** Why the last album-wide mark failed, else null. */
  markError: Error | null;
  onMark: SendMark;
}> ) {
  const line = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();
  const status = useLyricsBackfillStatus();
  const start = useStartAlbumLyricsFetch(albumId);
  const stop = useStopLyricsBackfill();
  const job = status.data;
  const isThisAlbum = job?.album_id === albumId;
  const runningThis = job?.phase === "running" && isThisAlbum;
  const otherRunning = job?.phase === "running" && !isThisAlbum;
  const terminalThis =
    isThisAlbum && (job?.phase === "done" || job?.phase === "stopped");
  const phase = job?.phase;

  // When THIS album's job ends, the per-track has_lyrics flags are stale — refresh.
  useEffect(() => {
    if (isThisAlbum && (phase === "done" || phase === "stopped" || phase === "failed")) {
      void queryClient.invalidateQueries({ queryKey: ["album", albumId] });
    }
  }, [isThisAlbum, phase, albumId, queryClient]);

  return (
    <div
      ref={line}
      tabIndex={-1}
      className="focus-ring flex flex-wrap items-center gap-3 rounded-sm"
    >
      {runningThis && job ? (
        <output key="running" className="flex flex-wrap items-center gap-3">
          <Spinner className="text-muted-foreground size-4 shrink-0 animate-spin" aria-hidden="true" />
          <span className="text-muted-foreground text-sm">
            Fetching lyrics… {job.processed} / {job.total} · found {job.found}
            {/* Shown only when there is one — this line stays deliberately terse,
                but on an album of instrumentals a bare "found 0" reads as a stall
                rather than as answers landing. */}
            {job.instrumental > 0 && ` · instrumental ${job.instrumental}`}
          </span>
          <Button variant="outline" size="sm" onClick={() => stop.mutate()} disabled={stop.isPending}>
            Stop
          </Button>
        </output>
      ) : (
        // A live region, so a mark is heard as well as seen: its counts are the
        // one text on the page that changes with every mark. `aria-live` is
        // spelled out for the reason in MarkError.
        <output key="coverage" aria-live="polite" className="text-muted-foreground text-sm">
          {withLyrics} of {total} tracks have lyrics
          {/* Named only when there are any: the fetch button counts only real
              gaps, so without this the two numbers look like a miscount. */}
          {instrumental > 0 && ` · ${instrumental} instrumental`}
        </output>
      )}
      {/* One flex item, so the menu never wraps to a line without its button. */}
      {(missing > 0 || instrumental > 0) && (
        <div className="flex items-center gap-1">
          {missing > 0 && !runningThis && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => start.mutate()}
              disabled={start.isPending || otherRunning}
            >
              {start.isPending ? (
                <>
                  <Spinner className="size-4 animate-spin" aria-hidden="true" /> Starting…
                </>
              ) : (
                `Fetch missing lyrics (${missing})`
              )}
            </Button>
          )}
          <AlbumInstrumentalMenu
            missing={missing}
            instrumental={instrumental}
            disabled={marking || runningThis || otherRunning}
            onMark={(request) => onMark(request, line.current)}
          />
        </div>
      )}
      {otherRunning && (
        <span className="text-muted-foreground text-sm">another lyrics job is running</span>
      )}
      {terminalThis && job && (
        <output className="text-muted-foreground text-sm">
          {/* Skips are named because a track flagged instrumental is skipped by
              every fetch — without the counter such an album reports all zeros. */}
          Last fetch: {job.found} added · {job.instrumental} instrumental · {job.not_found} none ·{" "}
          {job.failed} failed · {job.skipped} skipped
          {job.writes_enabled ? "" : " · not written to files (enable writes in config)"}
        </output>
      )}
      {start.isError && !runningThis && (
        <span className="text-destructive text-sm" role="alert">
          {(start.error as Error).message}
        </span>
      )}
      <MarkError error={markError} />
    </div>
  );
}

function LoadErrorState({ onRetry }: Readonly<{ onRetry: () => void }>) {
  return (
    <div className="flex flex-col gap-6">
      {/* Artist unknown on error — the escape keeps the BackLink to the roster. */}
      <BackLink to="/artists" label="Artists" />
      <ErrorState
        message="Couldn’t load this album. The library didn’t respond. Check the backend and try again."
        onRetry={onRetry}
      />
    </div>
  );
}
