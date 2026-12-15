import { useId, useState } from "react";

import {
  type SoulseekTransfer,
  type SoulseekTransferFolder,
  useSoulseekDownloads,
} from "@/api/useSoulseek";
import { Expand } from "@/components/icons";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { SectionLabel } from "@/components/system/SectionLabel";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import { LIST_CLASS } from "@/pages/find/ResultsSkeleton";
import { sortFiles } from "@/pages/find/soulseekFiles";
import {
  fileLine,
  folderName,
  folderSummary,
  formatSpeed,
  STATE_WORDS,
} from "@/pages/find/soulseekTransfers";

/**
 * slskd's downloads, in slskd's order: per person, each of their folders one
 * row, and a folder's files on demand. slskd keeps finished downloads until
 * they are cleared in slskd, so the list grows by an album's 10 to 30 files at
 * a time; a closed folder is one line ("Done · 28 files"), which keeps a long
 * list short. Nothing here cancels, clears or retries: that is slskd's page.
 *
 * The list reads itself again while a file is queued or downloading (see
 * `useSoulseekDownloads`). Rendered only once slskd is set up.
 *
 * `besideSortRow`: the results beside it open with their Sort row
 * (`opensWithSortRow`), which the label lines up with at xl.
 */
export function SoulseekDownloads({ besideSortRow }: Readonly<{ besideSortRow: boolean }>) {
  const downloads = useSoulseekDownloads();

  let body;
  if (downloads.isPending) {
    // One person's group, shaped like the loaded one: the name's 20 px line,
    // `gap-2`, then rows of the folder's 20 px line, `gap-1` and its 16 px
    // summary line (64 px with `py-3`).
    body = (
      <PageSkeleton announce="Loading downloads…">
        <div className="flex flex-col gap-2">
          <div className="flex h-5 items-center">
            <Skeleton className="h-3.5 w-24" />
          </div>
          <div className={LIST_CLASS}>
            {[0, 1].map((bone) => (
              <div key={bone} className="flex flex-col gap-1 px-4 py-3">
                <div className="flex h-5 items-center">
                  <Skeleton className="h-3.5 w-1/2" />
                </div>
                <div className="flex h-4 items-center pl-6">
                  <Skeleton className="h-3 w-1/3" />
                </div>
              </div>
            ))}
          </div>
        </div>
      </PageSkeleton>
    );
  } else if (downloads.isError) {
    body = (
      <ErrorState
        variant="inline"
        message={downloads.error.message}
        onRetry={() => void downloads.refetch()}
      />
    );
  } else if (downloads.data.people.length === 0) {
    body = <p className="text-muted-foreground text-sm">No downloads yet.</p>;
  } else {
    body = (
      <ul className="flex flex-col gap-4">
        {downloads.data.people.map((person) => (
          <li key={person.username} className="flex min-w-0 flex-col gap-2">
            {/* A stranger's name: isolated, and wrapping anywhere. */}
            <h3 className="min-w-0 text-sm font-medium wrap-anywhere">
              <bdi>{person.username}</bdi>
            </h3>
            <ul className={LIST_CLASS}>
              {person.folders.map((folder) => (
                <FolderRow key={folder.path} folder={folder} />
              ))}
            </ul>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <section aria-labelledby="find-soulseek-downloads" className="flex min-w-0 flex-col gap-3">
      {/* At xl this column sits beside the results. When they open with the
          Sort row, as tall as its segmented control (34 px) with its words
          centred in it, the label's line takes the same height and is centred
          the same way, so DOWNLOADS and "Sort by" share one top edge (owner,
          2026-12-08: the two columns' first rows line up, see FindMusicPage).
          Otherwise (the prompt, searching, nothing found, a failure) the label
          keeps its own 20 px line, level with the top of what the left column
          shows first, as the YouTube Music side's is, so switching source
          does not move it. Below xl the list sits under the results, and the
          label keeps its own line. */}
      <div className={cn("flex items-center", besideSortRow && "xl:min-h-8.5")}>
        <SectionLabel id="find-soulseek-downloads">Downloads</SectionLabel>
      </div>
      {body}
    </section>
  );
}

/** One folder of downloads: its name, which opens its files, then its state
 * in one word and how far it is. While it downloads, a bar and its speed. */
function FolderRow({ folder }: Readonly<{ folder: SoulseekTransferFolder }>) {
  const [open, setOpen] = useState(false);
  const filesId = useId();
  const name = folderName(folder.path);
  const summary = folderSummary(folder.files);
  const downloading = summary.state === "downloading";
  const finished = summary.state !== "queued" && !downloading;

  return (
    <li className="flex min-w-0 flex-col gap-1 px-4 py-3">
      {/* 24 px tall (`py-0.5` round the 20 px line), the Tracks disclosure's
          height, and `-my-0.5` gives the 4 px back to the row, so the target
          grows and nothing under it moves. */}
      <button
        type="button"
        aria-expanded={open}
        aria-controls={filesId}
        onClick={() => setOpen((was) => !was)}
        className="focus-ring -my-0.5 flex min-w-0 items-start gap-2 rounded-sm py-0.5 text-left text-sm font-medium"
      >
        {/* One line box tall, so the caret centres on the name's first line. */}
        <span className="flex h-lh shrink-0 items-center">
          <Expand
            aria-hidden="true"
            className={cn("size-4 transition-transform", !open && "-rotate-90")}
          />
        </span>
        <bdi className="min-w-0 wrap-anywhere">{name}</bdi>
      </button>
      <p className="text-muted-foreground pl-6 text-xs tabular-nums">
        {/* The folder's word is its live region: a change (Queued →
            Downloading → Done) is announced, the counts and the speed that
            move every poll are not. The unseen name says which folder. */}
        <output className={cn(summary.state === "failed" && "text-destructive")}>
          <span className="sr-only">{name}: </span>
          {STATE_WORDS[summary.state]}
        </output>
        {`${SEGMENT_SEP}${summary.detail}`}
      </p>
      {downloading && (
        <div className="flex items-center gap-3 pl-6">
          {/* The shadcn Progress primitive's own bar, sized like the YouTube
              Music list's. */}
          <Progress
            value={summary.percent}
            aria-label={`${name} progress`}
            className="bg-muted h-1.5 min-w-0 flex-1"
          />
          <span className="text-muted-foreground shrink-0 text-xs tabular-nums">
            {formatSpeed(summary.speed)}
          </span>
        </div>
      )}
      {/* Always in the DOM, so the button's `aria-controls` points at
          something; its files mount only while open, by name, in the order
          the result table listed them. */}
      <ul id={filesId} hidden={!open} className="flex flex-col gap-2 pt-1 pl-6">
        {open &&
          sortFiles(folder.files).map((file) => (
            <FileRow key={file.id} file={file} line={fileLine(file, finished)} />
          ))}
      </ul>
    </li>
  );
}

/** A file's name, and its line unless it has none (a file that arrived, once
 * its folder is finished). */
function FileRow({ file, line }: Readonly<{ file: SoulseekTransfer; line: string | null }>) {
  return (
    <li className="flex min-w-0 flex-col">
      <bdi className="min-w-0 text-sm wrap-anywhere">{file.name}</bdi>
      {line !== null && (
        <span
          className={cn(
            "text-muted-foreground text-xs tabular-nums",
            file.state === "failed" && "text-destructive",
          )}
        >
          {line}
        </span>
      )}
    </li>
  );
}
