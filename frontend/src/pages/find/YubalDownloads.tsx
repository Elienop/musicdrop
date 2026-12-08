import { isActiveJob, type YubalJob, useYubalJobs } from "@/api/useYubal";
import { AlbumRow } from "@/components/system/AlbumRow";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";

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

/** A codec as people write it. yubal reports `OPUS`; the rest of its codecs
 * are acronyms (MP3, AAC, FLAC), which stay as reported. */
const CODEC_NAMES: Readonly<Record<string, string>> = { opus: "Opus", vorbis: "Vorbis" };

function codecName(codec: string): string {
  return CODEC_NAMES[codec.toLowerCase()] ?? codec;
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

/** yubal's downloads, newest first, as MusicDrop's list route returns them. The
 * list refreshes itself while one is active (see `useYubalJobs`). Rendered
 * only once yubal is set up, so it never asks a yubal that isn't there. */
export function YubalDownloads() {
  const jobs = useYubalJobs(true);

  let body;
  if (jobs.isPending) {
    body = (
      <PageSkeleton announce="Loading downloads…">
        <div className="border-border flex flex-col gap-3 rounded-xl border p-4">
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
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
      <ul className="border-border divide-border divide-y overflow-hidden rounded-xl border">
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
  // Until yubal has read the link, the link is the only label the job has. It
  // came from yubal, so it is shown as text and never made a link.
  const label = job.title ?? job.url;
  const active = isActiveJob(job);
  const percent = Math.min(100, Math.max(0, Math.round(job.progress)));
  const audio = audioLine(job);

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
                (Downloading → Done) is announced, the per-poll percent is not. */}
            <output className={cn(job.status === "failed" && "text-destructive")}>
              {STATUS_WORDS[job.status]}
            </output>
            {active && job.status !== "pending" && `${SEGMENT_SEP}${percent}%`}
            {audio !== null && `${SEGMENT_SEP}${audio}`}
          </span>
        }
      />
      {active && (
        <div className="px-4 pb-3">
          <Progress value={percent} aria-label={`${label} progress`} />
        </div>
      )}
    </li>
  );
}
