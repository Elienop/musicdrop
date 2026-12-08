import { type SubmitEvent, useState } from "react";
import { Link, useSearchParams } from "react-router";

import {
  MAX_QUERY_LENGTH,
  type YoutubeMusicAlbum,
  type YoutubeMusicSong,
  useSendToYubal,
  useYoutubeMusicSearch,
  useYubalSettings,
} from "@/api/useYubal";
import { Add, FindMusic, Info, Search, Spinner, Success } from "@/components/icons";
import { AlbumRow } from "@/components/system/AlbumRow";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageBody, PageHeader } from "@/components/system/PageHeader";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { StatusBanner } from "@/components/system/StatusBanner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDuration, SEGMENT_SEP } from "@/lib/format";
import { YubalDownloads } from "@/pages/find/YubalDownloads";

/** The setup line's id: a disabled Add points at it, so the reason Add is
 * unavailable is read with the button. */
const SETUP_HINT_ID = "find-yubal-setup";

const LIST_CLASS = "border-border divide-border divide-y overflow-hidden rounded-xl border";

/**
 * /find — Find music. Searches YouTube Music (the one source today; the line
 * under the title names it, and is where a source switch goes once slskd joins
 * as a second one) and sends a chosen song or album to yubal with Add.
 * yubal's downloads list beside the results on a wide screen, below them
 * otherwise.
 *
 * The query lives in the URL (`?q=`), so a search survives a reload and Back
 * returns to the previous one. It is set on submit only: each search is two
 * YouTube Music calls, about 2 s, so it never runs per keystroke.
 *
 * Search needs nothing set up. Add needs yubal: until its address is saved,
 * Add is disabled, one line says where to set it up, and the Downloads list is
 * neither shown nor fetched.
 */
export function FindMusicPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const q = (searchParams.get("q") ?? "").trim().slice(0, MAX_QUERY_LENGTH);
  const settings = useYubalSettings();
  const configured = settings.data?.configured === true;
  const search = useYoutubeMusicSearch(q);

  function handleSearch(next: string) {
    // The same query again is a request to run it again (after a failure, say):
    // the URL would not change, so nothing else would.
    if (next === q) void search.refetch();
    else setSearchParams({ q: next });
  }

  return (
    <PageBody>
      <PageHeader title="Find music" meta="Searching YouTube Music" />
      {settings.data?.configured === false && (
        <StatusBanner tone="neutral" icon={Info}>
          <p id={SETUP_HINT_ID}>
            To add music, set up yubal in{" "}
            <Link
              to="/settings/integrations"
              className="text-foreground focus-ring rounded-sm underline"
            >
              Settings → Integrations
            </Link>
            .
          </p>
        </StatusBanner>
      )}
      {settings.isError && (
        <StatusBanner
          tone="destructive"
          action={
            <Button variant="outline" size="sm" onClick={() => void settings.refetch()}>
              Retry
            </Button>
          }
        >
          Couldn’t check yubal’s setup.
        </StatusBanner>
      )}
      <div className="grid gap-8 xl:grid-cols-[minmax(0,1fr)_20rem] xl:items-start">
        <div className="flex min-w-0 flex-col gap-6">
          <SearchForm query={q} onSearch={handleSearch} />
          <YoutubeMusicResults q={q} search={search} canAdd={configured} />
        </div>
        {configured && <YubalDownloads />}
      </div>
    </PageBody>
  );
}

/** The search box. Submitting (Enter or the button) is the only thing that
 * searches; an empty box does nothing. When the URL's query changes (Back, a
 * link) the box takes it, so it always shows the query whose results are on
 * screen. That reset happens during render rather than by remounting: a
 * remount on submit would throw keyboard focus off the box. */
function SearchForm({
  query,
  onSearch,
}: Readonly<{ query: string; onSearch: (q: string) => void }>) {
  const [draft, setDraft] = useState(query);
  const [shownQuery, setShownQuery] = useState(query);
  if (query !== shownQuery) {
    setShownQuery(query);
    setDraft(query);
  }

  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = draft.trim();
    if (next) onSearch(next);
  }

  return (
    <form role="search" aria-label="YouTube Music" onSubmit={handleSubmit} className="flex gap-2">
      <Input
        type="search"
        aria-label="Search YouTube Music"
        placeholder="Song, album or artist"
        maxLength={MAX_QUERY_LENGTH}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
      />
      <Button type="submit">
        <Search aria-hidden="true" />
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
}: Readonly<{
  q: string;
  search: ReturnType<typeof useYoutubeMusicSearch>;
  canAdd: boolean;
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
        <ResultsSkeleton />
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
      {songs.length > 0 && (
        <section aria-labelledby="find-songs" className="flex flex-col gap-3">
          <SectionLabel id="find-songs">Songs</SectionLabel>
          <ul className={LIST_CLASS}>
            {songs.map((song) => (
              <SongRow key={song.url} song={song} canAdd={canAdd} />
            ))}
          </ul>
        </section>
      )}
      {albums.length > 0 && (
        <section aria-labelledby="find-albums" className="flex flex-col gap-3">
          <SectionLabel id="find-albums">Albums</SectionLabel>
          <ul className={LIST_CLASS}>
            {albums.map((album) => (
              <AlbumResultRow key={album.url} album={album} canAdd={canAdd} />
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

function SongRow({ song, canAdd }: Readonly<{ song: YoutubeMusicSong; canAdd: boolean }>) {
  return (
    <ResultRow
      cover={song.thumbnail_url}
      title={song.title}
      subtitle={songSubtitle(song)}
      meta={song.duration_seconds === null ? undefined : formatDuration(song.duration_seconds)}
      url={song.url}
      available={song.available}
      canAdd={canAdd}
    />
  );
}

function AlbumResultRow({
  album,
  canAdd,
}: Readonly<{ album: YoutubeMusicAlbum; canAdd: boolean }>) {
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
      url={album.url}
      available
      canAdd={canAdd}
    />
  );
}

/** One result: the compact row, its Add, and the line a failed Add leaves
 * under it. Each row owns its send, so one row's Sent or failure is its own.
 *
 * Add stays mounted from "Add" through "Adding…" to "Sent" and is never
 * `disabled` on the way: disabling the focused button would drop keyboard focus
 * to <body>. `aria-disabled` says it is inert, and the click is ignored. It IS
 * `disabled` while yubal is not set up, where nothing has focus on it to lose. */
function ResultRow({
  cover,
  title,
  subtitle,
  meta,
  url,
  available,
  canAdd,
}: Readonly<{
  cover: string | null;
  title: string;
  subtitle?: string;
  meta?: string;
  url: string;
  available: boolean;
  canAdd: boolean;
}>) {
  const send = useSendToYubal();
  const inert = send.isPending || send.isSuccess;

  function handleAdd() {
    if (inert) return;
    send.mutate(url);
  }

  const action = available ? (
      <Button
        variant="outline"
        size="sm"
        onClick={handleAdd}
        disabled={!canAdd}
        aria-disabled={inert || undefined}
        aria-describedby={canAdd ? undefined : SETUP_HINT_ID}
        aria-label={send.isSuccess ? `Sent ${title}` : `Add ${title}`}
        className="aria-disabled:pointer-events-none"
      >
        <AddLabel pending={send.isPending} sent={send.isSuccess} />
      </Button>
    ) : (
      // YouTube Music greys this song out: there is nothing to download.
      <span className="text-muted-foreground text-sm">Unavailable</span>
    );

  return (
    <li>
      <AlbumRow cover={cover} title={title} subtitle={subtitle} meta={meta} action={action} />
      {send.isError && (
        <p role="alert" className="text-destructive px-4 pb-3 text-sm">
          {send.error.message}
        </p>
      )}
    </li>
  );
}

function AddLabel({ pending, sent }: Readonly<{ pending: boolean; sent: boolean }>) {
  if (sent) {
    return (
      <>
        <Success aria-hidden="true" />
        Sent
      </>
    );
  }
  if (pending) {
    return (
      <>
        <Spinner className="animate-spin" aria-hidden="true" />
        Adding…
      </>
    );
  }
  return (
    <>
      <Add aria-hidden="true" />
      Add
    </>
  );
}

function ResultsSkeleton() {
  return (
    <div className="flex flex-col gap-3">
      <Skeleton className="h-4 w-16" />
      <div className={LIST_CLASS}>
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="flex items-center gap-3 px-4 py-3">
            <Skeleton className="size-10 shrink-0" />
            <div className="flex min-w-0 flex-1 flex-col gap-2">
              <Skeleton className="h-4 w-1/2" />
              <Skeleton className="h-3 w-1/3" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
