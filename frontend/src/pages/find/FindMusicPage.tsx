import { type SubmitEvent, useId, useState } from "react";
import { Link, useSearchParams } from "react-router";

import {
  useRunSoulseekSearch,
  useSoulseekConnection,
  useSoulseekSearch,
} from "@/api/useSoulseek";
import {
  MAX_QUERY_LENGTH,
  type YoutubeMusicAlbum,
  type YoutubeMusicSong,
  useSendToYubal,
  useRepeatYoutubeMusicSearch,
  useYoutubeMusicSearch,
  useYubalSettings,
} from "@/api/useYubal";
import {
  Add,
  Error as ErrorIcon,
  FindMusic,
  Info,
  Search,
  Spinner,
  Success,
} from "@/components/icons";
import { AlbumRow } from "@/components/system/AlbumRow";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageBody, PageHeader } from "@/components/system/PageHeader";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { StatusBanner } from "@/components/system/StatusBanner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDuration, plural, SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  AlbumTracksButton,
  AlbumTracksPanel,
  TRACKS_LINE_CLASS,
} from "@/pages/find/AlbumTracks";
import { ExplicitBadge } from "@/pages/find/ExplicitBadge";
import { LIST_CLASS, ResultsSkeleton } from "@/pages/find/ResultsSkeleton";
import { SOULSEEK_STATUS_ID, SoulseekConnectionLine } from "@/pages/find/SoulseekConnection";
import { SoulseekDownloads } from "@/pages/find/SoulseekDownloads";
import { opensWithSortRow, SoulseekResults } from "@/pages/find/SoulseekResults";
import { YubalDownloads } from "@/pages/find/YubalDownloads";

/** The setup line's id: a disabled Add points at it, so the reason Add is
 * unavailable is read with the button. */
const SETUP_HINT_ID = "find-yubal-setup";

type Source = "youtube" | "soulseek";

/** Each source's name (the switch, the header's line) and what its search box
 * says. The placeholder is only what to type: the label does the naming. */
const SOURCES: Record<Source, { name: string; placeholder: string }> = {
  youtube: { name: "YouTube Music", placeholder: "Song or album" },
  soulseek: { name: "Soulseek", placeholder: "Artist or album" },
};

const SOURCE_OPTIONS = [
  { value: "youtube", label: SOURCES.youtube.name },
  { value: "soulseek", label: SOURCES.soulseek.name },
];

/** The address's `?source=`: `soulseek`, or YouTube Music when absent (so
 * every link made before the switch still opens YouTube Music). */
function sourceOf(params: URLSearchParams): Source {
  return params.get("source") === "soulseek" ? "soulseek" : "youtube";
}

/** The header's line, PageHeader's polite live region: the source's name
 * until a search answers, then how many it found (0 included). */
function headerLine(source: Source, found: string | null): string {
  const name = SOURCES[source].name;
  return found === null ? name : `${found}${SEGMENT_SEP}${name}`;
}

function foundOnYoutube(search: ReturnType<typeof useYoutubeMusicSearch>): string | null {
  if (!search.isSuccess) return null;
  const count = search.data.songs.length + search.data.albums.length;
  return `${count} ${plural(count, "result")}`;
}

function foundOnSoulseek(count: number | undefined): string | null {
  return count === undefined ? null : `${count} ${plural(count, "person", "people")}`;
}

/** The address for `source` and `q`: `?source=` only for Soulseek, `?q=` only
 * when there is a query. */
function addressOf(source: Source, q: string): Record<string, string> {
  return {
    ...(source === "soulseek" ? { source } : {}),
    ...(q === "" ? {} : { q }),
  };
}

/** The library check on a result (owner, 2026-12-08, decisions #124): the
 * full title is in the library, or only another version of it is. */
function libraryBadge(library: YoutubeMusicSong["library"]) {
  if (library === "in_library") return <Badge variant="secondary">In your library</Badge>;
  if (library === "other_version") {
    return <Badge variant="outline">Other version in library</Badge>;
  }
  return undefined;
}

/**
 * /find — Find music, from one of two sources picked by the switch in the
 * header and kept in the address (`?source=soulseek`; absent is YouTube
 * Music). YouTube Music sends a chosen song or album to yubal with Add, with
 * yubal's downloads list beside the results on a wide screen, below them
 * otherwise. Soulseek searches through slskd and lists what people share, as
 * slskd's own page does (`SoulseekResults`), with slskd's downloads list in
 * the same place. Each source shows only its own list.
 *
 * The query lives in the URL (`?q=`), so a search survives a reload and Back
 * returns to the previous one. It is set on submit only: each search is two
 * YouTube Music calls, about 2 s, so it never runs per keystroke. Emptying the
 * box takes the query out of the URL at once, which costs no call: the page is
 * back at its prompt, and Back returns to the search. A search made from the
 * prompt takes the prompt's place in history, so Back from a search is always
 * the search before it (or the page before Find music), never an empty prompt
 * left behind by clearing the box.
 *
 * The box is shared by both sources: switching keeps the query and searches
 * the other source for it. A Soulseek search makes slskd ask the whole
 * network under the owner's name, so it is sent only by the owner's act
 * (submitting, switching to Soulseek, Retry), through `useRunSoulseekSearch`;
 * nothing else (a refocus, a remount, a reload) sends one.
 *
 * YouTube Music's search needs nothing set up. Add needs yubal: until its
 * address is saved, Add is disabled, one line says where to set it up, and the
 * Downloads list is neither shown nor fetched. Soulseek needs slskd set up and
 * connected: until it is, the line under the header says why and Search does
 * nothing. Its Downloads list needs slskd set up only (slskd keeps it while
 * disconnected), so it shows once the connection has been read and slskd is
 * set up.
 */
export function FindMusicPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const q = (searchParams.get("q") ?? "").trim().slice(0, MAX_QUERY_LENGTH);
  const source = sourceOf(searchParams);
  const onYoutube = source === "youtube";
  const settings = useYubalSettings();
  const configured = settings.data?.configured === true;
  // The setup line exists only once the settings SAY yubal is not set up: not
  // while they load, and not when they could not be read.
  const needsSetup = settings.data?.configured === false;
  // Each source's search reads only while its side is on screen.
  const search = useYoutubeMusicSearch(onYoutube ? q : "");
  const repeatYoutube = useRepeatYoutubeMusicSearch();
  const connection = useSoulseekConnection(!onYoutube);
  const soulseek = useSoulseekSearch(onYoutube ? "" : q);
  const runSoulseek = useRunSoulseekSearch();
  const soulseekReady = connection.data === "connected" && !connection.isError;
  // On the data, not `isSuccess`: a failed re-read (slskd down when the tab
  // regains focus) keeps the last answer but is no longer a success, and the
  // column would close and the layout jump. This keeps the column and its
  // layout only: the open folders in it stay while the list's own read still
  // succeeds, and close when that read fails too (its error line replaces
  // the list, `SoulseekDownloads`). The connection line says the read failed;
  // the list says its own.
  const slskdSetUp = connection.data !== undefined && connection.data !== "not_set_up";
  // Each source's Downloads, and the column it takes, once that source can
  // answer for it.
  const twoColumns = onYoutube ? configured : slskdSetUp;

  const meta = headerLine(
    source,
    onYoutube ? foundOnYoutube(search) : foundOnSoulseek(soulseek.data?.people.length),
  );

  function handleSearch(next: string) {
    // The same query again is a request to run it again (after a failure, say):
    // the URL would not change, so nothing else would.
    if (onYoutube && next === q) {
      void search.refetch();
      return;
    }
    if (onYoutube) repeatYoutube(next);
    else void runSoulseek(next, next === q);
    if (next !== q) setSearchParams(addressOf(source, next), { replace: q === "" });
  }

  function handleClear() {
    setSearchParams(addressOf(source, ""));
  }

  function handleSource(value: string) {
    const next: Source = value === "soulseek" ? "soulseek" : "youtube";
    if (next === source) return;
    // Pushed, so Back returns to the other source. YouTube Music searches by
    // its address; Soulseek only when asked, and here the switch is the ask.
    setSearchParams(addressOf(next, q));
    if (next === "soulseek" && q !== "") void runSoulseek(q, false);
  }

  return (
    <PageBody>
      <PageHeader
        title="Find music"
        meta={meta}
        actions={
          <SegmentedControl
            aria-label="Source"
            options={SOURCE_OPTIONS}
            value={source}
            onChange={handleSource}
          />
        }
      />
      {!onYoutube && <SoulseekConnectionLine connection={connection} />}
      {onYoutube && needsSetup && (
        <StatusBanner tone="neutral" icon={Info}>
          <p id={SETUP_HINT_ID}>
            To add music, set up yubal in{" "}
            <Link to="/settings/sources" className="text-foreground focus-ring rounded-sm underline">
              Settings → Sources
            </Link>
            .
          </p>
        </StatusBanner>
      )}
      {onYoutube && settings.isError && (
        <StatusBanner
          tone="destructive"
          icon={ErrorIcon}
          action={
            <Button variant="outline" size="sm" onClick={() => void settings.refetch()}>
              Retry
            </Button>
          }
        >
          Couldn’t check yubal’s setup.
        </StatusBanner>
      )}
      {/* Two columns only while Downloads is there: a column reserved for it
          and left empty gave the banner, the search box and the results three
          different right edges. 24rem is the app's side column (`w-96`, the
          artist and album pages); at 20rem every download row stacked.
          At xl the search box has the first row to itself and Downloads starts
          on the second, beside the results, so SONGS and DOWNLOADS and their
          two lists share one top edge (owner, 2026-12-08: Downloads started
          level with the search box, 4 px off the results list). There the left
          column's wrapper is `contents`, so its two children are grid rows; below
          xl it keeps their 24 px gap, and the grid's 32 px comes before
          Downloads. */}
      <div
        className={cn(
          "grid gap-8",
          twoColumns && "xl:grid-cols-[minmax(0,1fr)_24rem] xl:items-start xl:gap-y-6",
        )}
      >
        <div className={cn("flex min-w-0 flex-col gap-6", twoColumns && "xl:contents")}>
          {/* One box for both sources, at one place in the tree: switching
              keeps what is typed in it and the focus on the switch. */}
          <SearchForm
            source={source}
            query={q}
            busy={onYoutube ? search.isFetching : soulseek.isFetching}
            blockedBy={onYoutube || soulseekReady ? undefined : SOULSEEK_STATUS_ID}
            onSearch={handleSearch}
            onClear={handleClear}
          />
          <div className={cn("min-w-0", twoColumns && "xl:col-start-1 xl:row-start-2")}>
            {onYoutube ? (
              <YoutubeMusicResults
                q={q}
                search={search}
                canAdd={configured}
                hintId={needsSetup ? SETUP_HINT_ID : undefined}
              />
            ) : (
              <SoulseekResults
                q={q}
                search={soulseek}
                ready={soulseekReady}
                onRetry={() => void runSoulseek(q, true)}
              />
            )}
          </div>
        </div>
        {twoColumns && (
          <div className="min-w-0 xl:col-start-2 xl:row-start-2">
            {onYoutube ? (
              <YubalDownloads />
            ) : (
              <SoulseekDownloads besideSortRow={opensWithSortRow(q, soulseek)} />
            )}
          </div>
        )}
      </div>
    </PageBody>
  );
}

/** The search box. Submitting (Enter or the button) is the only thing that
 * searches. A box emptied while a search is on screen clears that search
 * (`onClear`), so an empty box never sits above old results; an empty box with
 * no search on screen does nothing. When the URL's query changes (Back, a link)
 * the box takes it, so it always shows the query whose results are on screen.
 * That reset happens during render rather than by remounting: a remount on
 * submit would throw keyboard focus off the box. `busy` swaps the button's
 * icon for the spinner while a search runs, a re-run included, whose old
 * results stay on screen meanwhile.
 *
 * `blockedBy` is the id of the line saying why this source cannot search now
 * (Soulseek not connected or not set up): Search is then `aria-disabled`, read
 * with that line, and submitting does nothing. Not `disabled`, which would
 * drop the focus of an owner who just pressed it. The box points at the same
 * line, so Enter in it doing nothing is explained there too. */
function SearchForm({
  source,
  query,
  busy,
  blockedBy,
  onSearch,
  onClear,
}: Readonly<{
  source: Source;
  query: string;
  busy: boolean;
  blockedBy?: string;
  onSearch: (q: string) => void;
  onClear: () => void;
}>) {
  const [draft, setDraft] = useState(query);
  const [shownQuery, setShownQuery] = useState(query);
  if (query !== shownQuery) {
    setShownQuery(query);
    setDraft(query);
  }
  const { name, placeholder } = SOURCES[source];

  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = draft.trim();
    if (next && blockedBy === undefined) onSearch(next);
  }

  return (
    <form role="search" aria-label={name} onSubmit={handleSubmit} className="flex gap-2">
      <Input
        type="search"
        aria-label={`Search ${name}`}
        placeholder={placeholder}
        maxLength={MAX_QUERY_LENGTH}
        aria-describedby={blockedBy}
        value={draft}
        onChange={(e) => {
          const next = e.target.value;
          setDraft(next);
          if (query !== "" && next.trim() === "") onClear();
        }}
      />
      <Button
        type="submit"
        aria-disabled={blockedBy === undefined ? undefined : true}
        aria-describedby={blockedBy}
        className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
      >
        {busy ? (
          <Spinner className="animate-spin" aria-hidden="true" />
        ) : (
          <Search aria-hidden="true" />
        )}
        Search
      </Button>
    </form>
  );
}

/** What the YouTube Music search shows: a prompt before the first search, then
 * bones, the failure line, nothing found, or the Songs and Albums sections. */
function YoutubeMusicResults({
  q,
  search,
  canAdd,
  hintId,
}: Readonly<{
  q: string;
  search: ReturnType<typeof useYoutubeMusicSearch>;
  canAdd: boolean;
  hintId?: string;
}>) {
  if (q.length === 0) {
    return (
      <EmptyState
        icon={FindMusic}
        title="Search YouTube Music"
        body="Find songs and albums to download."
      />
    );
  }
  if (search.isPending) {
    return (
      <PageSkeleton announce="Searching…">
        <div className="flex flex-col gap-3">
          <div className="flex h-5 items-center">
            <Skeleton className="h-3 w-16" />
          </div>
          <ResultsSkeleton rows={4} action />
        </div>
      </PageSkeleton>
    );
  }
  if (search.isError) {
    return (
      <ErrorState
        variant="inline"
        message={search.error.message}
        onRetry={() => void search.refetch()}
      />
    );
  }

  const { songs, albums } = search.data;
  if (songs.length === 0 && albums.length === 0) {
    return <EmptyState icon={Search} title={`No results for “${q}”`} body="Try a different term." />;
  }
  return (
    <div className="flex flex-col gap-8">
      {!search.data.library_checked && (
        <StatusBanner tone="neutral" icon={Info}>
          Couldn’t check your library.
        </StatusBanner>
      )}
      {songs.length > 0 && (
        <section aria-labelledby="find-songs" className="flex flex-col gap-3">
          <SectionLabel id="find-songs">Songs</SectionLabel>
          <ul className={LIST_CLASS}>
            {songs.map((song) => (
              <SongRow key={song.url} song={song} canAdd={canAdd} hintId={hintId} />
            ))}
          </ul>
        </section>
      )}
      {albums.length > 0 && (
        <section aria-labelledby="find-albums" className="flex flex-col gap-3">
          <SectionLabel id="find-albums">Albums</SectionLabel>
          <ul className={LIST_CLASS}>
            {albums.map((album) => (
              <AlbumResultRow key={album.url} album={album} canAdd={canAdd} hintId={hintId} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** "Artist, Artist · Album": who, and the album or single the song is from. */
function songSubtitle(song: YoutubeMusicSong): string | undefined {
  const parts = [song.artists.join(", "), song.album ?? ""].filter(Boolean);
  return parts.length > 0 ? parts.join(SEGMENT_SEP) : undefined;
}

function SongRow({
  song,
  canAdd,
  hintId,
}: Readonly<{ song: YoutubeMusicSong; canAdd: boolean; hintId?: string }>) {
  return (
    <ResultRow
      cover={song.thumbnail_url}
      title={song.title}
      subtitle={songSubtitle(song)}
      meta={song.duration_seconds === null ? undefined : formatDuration(song.duration_seconds)}
      explicit={song.explicit}
      library={song.library}
      url={song.url}
      available={song.available}
      canAdd={canAdd}
      hintId={hintId}
    />
  );
}

function AlbumResultRow({
  album,
  canAdd,
  hintId,
}: Readonly<{ album: YoutubeMusicAlbum; canAdd: boolean; hintId?: string }>) {
  // "Single · 2024": YouTube Music's own word for it, and the year.
  const meta = [album.kind, album.year === null ? null : String(album.year)]
    .filter((part): part is string => Boolean(part))
    .join(SEGMENT_SEP);
  return (
    <ResultRow
      cover={album.thumbnail_url}
      title={album.title}
      subtitle={album.artists.length > 0 ? album.artists.join(", ") : undefined}
      meta={meta || undefined}
      explicit={album.explicit}
      library={album.library}
      url={album.url}
      available
      canAdd={canAdd}
      hintId={hintId}
      playlistId={album.playlist_id}
    />
  );
}

/** One result: the compact row, its Add, and the line a failed Add leaves
 * under it. Each row owns its send, so one row's Sent or failure is its own.
 *
 * Add stays mounted from "Add" through sending to "Sent" and is never
 * `disabled` on the way: disabling the focused button would drop keyboard focus
 * to <body>. `aria-disabled` says it is inert (dimmed, like every house
 * aria-disabled button), and the click is ignored. It IS `disabled` while
 * yubal is not set up, where nothing has focus on it to lose. Sending keeps the
 * word "Add" and swaps only the icon, so the button keeps its width (the title
 * is not re-truncated) and its name keeps its visible label. */
function ResultRow({
  cover,
  title,
  subtitle,
  meta,
  explicit,
  library,
  url,
  available,
  canAdd,
  hintId,
  playlistId,
}: Readonly<{
  cover: string | null;
  title: string;
  subtitle?: string;
  meta?: string;
  explicit: boolean;
  library: YoutubeMusicSong["library"];
  url: string;
  available: boolean;
  canAdd: boolean;
  hintId?: string;
  /** An album's playlist id: the row can open the album's tracks. */
  playlistId?: string;
}>) {
  const send = useSendToYubal();
  const inert = send.isPending || send.isSuccess;
  const [tracksOpen, setTracksOpen] = useState(false);
  const tracksId = useId();

  // The library badge takes a line of its own under the row (owner,
  // 2026-12-08): at 320 px the text column is 105 px and "Other version in
  // library" is 139 px, so on the meta line it was clipped. The line starts
  // where the title starts (px-4 + the 40 px cover + gap-3 = 68 px, `pl-17`)
  // and may run under Add, which sits beside the lines above. An album's
  // "Tracks" leads that line, so every album's opens at the same x whether
  // or not it has a badge; the badge keeps its own id for Add to point at.
  const badgeId = useId();
  const badge = libraryBadge(library);

  // The badge's line comes AFTER the Add button in the reading order, so
  // tabbing from one Add to the next never hears it: a song and an album
  // with the same title both sound like "Add Sofa King". Point the button
  // at the ids that exist — the badge's, and the setup hint's when Add is
  // disabled for want of yubal — so their text is read with the button.
  const describeIds = [badge !== undefined ? badgeId : undefined, hintId].filter(
    (id): id is string => id !== undefined,
  );

  function handleAdd() {
    // An aria-disabled button still takes Enter and Space: this is what stops a
    // second send from a pending or Sent Add.
    if (inert) return;
    send.mutate(url);
  }

  // Add stays inline at every width (owner, 2026-12-08, exception to decisions
  // #41 like the inbox row): it is one control, and the title never starves
  // (measured 105 px at 320, 145 px at 360).
  const action = available ? (
    <Button
      variant="outline"
      size="sm"
      onClick={handleAdd}
      disabled={!canAdd}
      aria-disabled={inert || undefined}
      aria-describedby={describeIds.length > 0 ? describeIds.join(" ") : undefined}
      aria-label={send.isSuccess ? `Sent ${title}` : `Add ${title}`}
      className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
    >
      <AddLabel pending={send.isPending} sent={send.isSuccess} />
    </Button>
  ) : (
    // YouTube Music greys this song out: there is nothing to download.
    <span className="text-muted-foreground text-sm">Unavailable</span>
  );

  return (
    <li>
      <AlbumRow
        cover={cover}
        title={title}
        subtitle={subtitle}
        meta={meta}
        badge={explicit ? <ExplicitBadge /> : undefined}
        action={action}
      />
      {/* Directly under the row it speaks for: above the Tracks line, so it
          never lands between Tracks and the list that button opens. */}
      {send.isError && (
        <p role="alert" className="text-destructive px-4 pb-3 text-sm">
          {send.error.message}
        </p>
      )}
      {(badge !== undefined || playlistId !== undefined) && (
        <div className={cn(TRACKS_LINE_CLASS, "-mt-2")}>
          {playlistId !== undefined && (
            <AlbumTracksButton
              albumTitle={title}
              open={tracksOpen}
              controls={tracksId}
              onToggle={() => setTracksOpen((open) => !open)}
            />
          )}
          {badge !== undefined && <span id={badgeId}>{badge}</span>}
        </div>
      )}
      {/* Always mounted, so "Sent" is announced when it lands (the
          AddToPlaylistMenu idiom). */}
      {available && (
        <output className="sr-only">{send.isSuccess ? `Sent ${title} to yubal` : ""}</output>
      )}
      {/* Last, right under the Tracks line whose button opens it. */}
      {playlistId !== undefined && (
        <AlbumTracksPanel id={tracksId} open={tracksOpen} playlistId={playlistId} />
      )}
    </li>
  );
}

function AddLabel({ pending, sent }: Readonly<{ pending: boolean; sent: boolean }>) {
  if (sent) {
    return (
      <>
        <Success className="text-success" aria-hidden="true" />
        Sent
      </>
    );
  }
  return (
    <>
      {pending ? (
        <Spinner className="animate-spin" aria-hidden="true" />
      ) : (
        <Add aria-hidden="true" />
      )}
      Add
    </>
  );
}
