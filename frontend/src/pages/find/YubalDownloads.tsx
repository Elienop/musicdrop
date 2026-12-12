import { useId, useState } from "react";

import { type YubalJob, useYubalJobs } from "@/api/useYubal";
import { AlbumRow } from "@/components/system/AlbumRow";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { Progress } from "@/components/ui/progress";
import { SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  AlbumTracksButton,
  AlbumTracksPanel,
  TRACKS_LINE_CLASS,
} from "@/pages/find/AlbumTracks";
import { currentTrackLine, totalsLine } from "@/pages/find/downloadTracks";
import { LIST_CLASS, ResultsSkeleton } from "@/pages/find/ResultsSkeleton";

/** yubal's status, in words. */
const STATUS_WORDS: Record<YubalJob["status"], string> = {
  pending: "Queued",
  fetching_info: "Reading link",
  downloading: "Downloading",
  // yubal tags and files what it downloaded. Not "Importing": that is the
  // word for MusicDrop's own import, which comes after, from yubal's folder.
  importing: "Finishing",
  completed: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** The statuses whose track lists have no marks: a download yubal failed or
 * cancelled. yubal reports no totals for one either. */
const UNMARKED: ReadonlySet<YubalJob["status"]> = new Set(["failed", "cancelled"]);

/** A codec as people write it. yubal reports `OPUS`; the rest of its codecs
 * are acronyms (MP3, AAC, FLAC), which stay as reported. */
const CODEC_NAMES: Readonly<Record<string, string>> = { opus: "Opus", vorbis: "Vorbis" };

/** Only the table's own keys: yubal's text read through a plain object would
 * otherwise find what every object inherits (`constructor`, `toString`). */
function codecName(codec: string): string {
  const key = codec.toLowerCase();
  return Object.hasOwn(CODEC_NAMES, key) ? CODEC_NAMES[key] : codec;
}

/** "Opus · 140 kbps" — only for a finished download, the one state yubal has
 * measured it in. Null when it reported neither. */
function audioLine(job: YubalJob): string | null {
  if (job.status !== "completed") return null;
  const parts = [
    job.audio_codec === null ? null : codecName(job.audio_codec),
    job.audio_bitrate === null ? null : `${Math.round(job.audio_bitrate)} kbps`,
  ].filter((part): part is string => part !== null);
  return parts.length > 0 ? parts.join(SEGMENT_SEP) : null;
}

/** A link yubal has not read yet, without its origin, so two link-only rows
 * differ where they differ: `watch?v=…`, `playlist?list=…`. Only an http(s)
 * link is shortened; anything else is shown whole. */
function linkText(url: string): string {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return url;
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return url;
  const rest = `${parsed.pathname}${parsed.search}`.replace(/^\//, "");
  return rest === "" ? url : rest;
}

/** yubal's downloads, newest first, as MusicDrop's list route returns them. The
 * list refreshes itself while one is active (see `useYubalJobs`). Rendered
 * only once yubal is set up, so it never asks a yubal that isn't there. */
export function YubalDownloads() {
  const jobs = useYubalJobs();

  let body;
  if (jobs.isPending) {
    body = (
      <PageSkeleton announce="Loading downloads…">
        <ResultsSkeleton rows={2} />
      </PageSkeleton>
    );
  } else if (jobs.isError) {
    body = (
      <ErrorState
        variant="inline"
        message={jobs.error.message}
        onRetry={() => void jobs.refetch()}
      />
    );
  } else if (jobs.data.jobs.length === 0) {
    body = <p className="text-muted-foreground text-sm">No downloads yet.</p>;
  } else {
    body = (
      <ul className={LIST_CLASS}>
        {jobs.data.jobs.map((job) => (
          <DownloadRow key={job.id} job={job} />
        ))}
      </ul>
    );
  }

  return (
    <section aria-labelledby="find-downloads" className="flex min-w-0 flex-col gap-3">
      <SectionLabel id="find-downloads">Downloads</SectionLabel>
      {body}
    </section>
  );
}

function DownloadRow({ job }: Readonly<{ job: YubalJob }>) {
  const [tracksOpen, setTracksOpen] = useState(false);
  const tracksId = useId();
  // Until yubal has read the link, the link is the only label the job has. It
  // came from yubal, so it is shown as text and never made a link.
  const label = job.title ?? linkText(job.url);
  // yubal moves a job to `downloading` only once its FIRST track has ended
  // (v0.10.0): while it downloads track 1 the job still says `fetching_info`,
  // and a one-song download says it throughout. So a `fetching_info` job reads
  // "Downloading" while `live`'s last track is open (`outcome: null`): the one
  // yubal is on. Only an open one counts: yubal's log has no job id, so just
  // after Add, a link yubal downloaded before shows that run's tracks, all
  // ended, until yubal logs the new run; that is still "Reading link". A
  // genuine `fetching_info` job with tracks always has an open last one, since
  // the first track to end moves it to `downloading`. What the rule leaves: a
  // previous run cut off mid-track still has an open last track (BACKLOG).
  // The word is the same "Downloading" either way, so yubal's own later
  // `fetching_info` → `downloading` changes nothing in the status region.
  const downloading =
    job.status === "downloading" ||
    (job.status === "fetching_info" && job.live?.tracks.at(-1)?.outcome === null);
  const statusWord = downloading ? STATUS_WORDS.downloading : STATUS_WORDS[job.status];
  // The bar and the percent show only while yubal is downloading: queued and
  // reading the link have no progress yet, and what yubal's `progress` holds
  // while it finishes (`importing`) could not be confirmed from its API.
  const percent = Math.min(100, Math.max(0, Math.round(job.progress)));
  const audio = audioLine(job);
  // Only an album's own playlist id (`OLAK5uy_…`) names a track list, and it
  // is all the tracks route accepts. A single track's `playlist_id` is its
  // video id; and yubal calls a download an `album` by its content, so a
  // playlist that holds exactly one whole album is an `album` with a `PL…` id.
  const albumId =
    job.kind === "album" && job.playlist_id?.startsWith("OLAK5uy_") ? job.playlist_id : null;
  // Marks key on `live` and on yubal's status, never on the status word
  // alone. A completed download keeps only its "Failed" marks (owner,
  // 2026-12-12), so with nothing failed, or no `live`, its list has none.
  const marks = UNMARKED.has(job.status)
    ? undefined
    : {
        live: job.live,
        importing: job.status === "importing",
        finished: job.status === "completed",
      };
  // Shown only under `downloading`, beside the bar.
  const onTrack = currentTrackLine(job.live);
  const totals = totalsLine(job.totals);

  return (
    <li>
      <AlbumRow
        cover={job.thumbnail_url}
        title={label}
        subtitle={job.artist ?? undefined}
        meta={
          // One span: the meta slot is a flex box, and a separator left as its
          // own flex item would lose the space before its middot.
          <span>
            {/* The status word is the row's live region: a transition
                (Downloading → Done) is announced, the per-poll percent is not.
                The title inside it, unseen, says which download moved. */}
            <output className={cn(job.status === "failed" && "text-destructive")}>
              <span className="sr-only">{label}: </span>
              {statusWord}
            </output>
            {downloading && `${SEGMENT_SEP}${percent}%`}
            {audio !== null && `${SEGMENT_SEP}${audio}`}
          </span>
        }
      />
      {downloading && (
        <div className="flex items-center gap-3 px-4 pb-3">
          {/* The shadcn Progress primitive's own bar, sized like
              JobProgress's. The fill's leading edge stays square: that is
              the primitive's default, and we do not override a primitive's
              defaults for looks. */}
          <Progress
            value={percent}
            aria-label={`${label} progress`}
            className="bg-muted h-1.5 min-w-0 flex-1"
          />
          {/* Which track, beside the bar (JobProgress's "3 / 8" place). Not
              part of the status region: it moves every poll, and the status
              word is the row's one announcement. */}
          {onTrack !== null && (
            <span className="text-muted-foreground shrink-0 text-xs tabular-nums">{onTrack}</span>
          )}
        </div>
      )}
      {(albumId !== null || totals !== null) && (
        // Under the bar while there is one; tucked under the row like the
        // result rows' badge line once there is not.
        <div className={cn(TRACKS_LINE_CLASS, !downloading && "-mt-2")}>
          {albumId !== null && (
            <AlbumTracksButton
              albumTitle={label}
              open={tracksOpen}
              controls={tracksId}
              onToggle={() => setTracksOpen((open) => !open)}
            />
          )}
          {totals !== null && <span className="min-w-0">{totals}</span>}
        </div>
      )}
      {albumId !== null && (
        <AlbumTracksPanel id={tracksId} open={tracksOpen} playlistId={albumId} marks={marks} />
      )}
    </li>
  );
}
