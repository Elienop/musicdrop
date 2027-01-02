import { useId, useState } from "react";
import { useSearchParams } from "react-router";

import { type ActivityLogLine, useActivityLog } from "@/api/useActivityLog";
import { Activity, Expand, Success, Warning } from "@/components/icons";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { StatusBanner } from "@/components/system/StatusBanner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import { lineTime } from "@/pages/settings/activity/activityTime";
import { countText } from "@/pages/settings/activity/activityWords";
import { ProblemsSwitch } from "@/pages/settings/activity/ProblemsSwitch";
import { ShowMore } from "@/pages/settings/activity/RunItems";
import { useFocusFirstNew } from "@/pages/settings/activity/useFocusFirstNew";

/** A record with more lines than this, a traceback mostly, starts folded. */
const OPEN_LINES = 6;

const LEVELS: Readonly<
  Record<ActivityLogLine["level"], { word: string; tone?: string }>
> = {
  INFO: { word: "Info" },
  WARNING: { word: "Warning", tone: "text-warning" },
  ERROR: { word: "Error", tone: "text-destructive" },
  CRITICAL: { word: "Critical", tone: "text-destructive" },
};

type Log = ReturnType<typeof useActivityLog>;

/** What MusicDrop wrote to its log. Read when opened and on Refresh only, so
 * the lines stay where they are while someone reads them. */
export function LogView() {
  const [params, setParams] = useSearchParams();
  const problemsOnly = params.get("problems") === "1";
  const log = useActivityLog({ problemsOnly });

  function showProblems(on: boolean) {
    setParams(
      (was) => {
        const copy = new URLSearchParams(was);
        if (on) copy.set("problems", "1");
        else copy.delete("problems");
        return copy;
      },
      // As on the history: Back leaves the view, not one press of a filter.
      { replace: true },
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {/* Here in every state, so a press keeps its focus. The failure comes
          last: on a phone it wraps under the two, and neither moves. */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <ProblemsSwitch checked={problemsOnly} onChange={showProblems} />
        <Button
          variant="outline"
          size="sm"
          aria-disabled={log.isFetching || undefined}
          className="aria-disabled:opacity-50"
          onClick={() => {
            if (!log.isFetching) void log.refetch();
          }}
        >
          Refresh
        </Button>
        {/* A query keeps its last error while it reads again, and by then the
            error may be Show older's. */}
        {log.isRefetchError && !log.isFetching && (
          <p role="alert" className="text-destructive text-sm">
            Couldn’t refresh.
          </p>
        )}
      </div>
      {/* Another list: what was unfolded or failed in this one is not its. */}
      <LogPages key={String(problemsOnly)} log={log} problemsOnly={problemsOnly} />
    </div>
  );
}

function LogPages({
  log,
  problemsOnly,
}: Readonly<{ log: Log; problemsOnly: boolean }>) {
  const pages = log.data?.pages ?? [];
  const lines = pages.flatMap((page) => page.lines);
  const { listRef, expectMore } = useFocusFirstNew(lines.length);

  if (log.data === undefined) {
    return log.isError ? (
      <ErrorState
        variant="inline"
        message="Couldn’t load the log."
        onRetry={() => void log.refetch()}
      />
    ) : (
      <LogBones />
    );
  }
  const available = pages.every((page) => page.available);
  const linesLost = pages.some((page) => page.write_failed);
  return (
    <>
      {!available && (
        <StatusBanner tone="warning" icon={Warning}>
          <span className="wrap-anywhere">
            The log is unavailable. Check MUSICDROP_ACTIVITY_DIR.
          </span>
        </StatusBanner>
      )}
      {linesLost && (
        <StatusBanner tone="warning" icon={Warning}>
          Some lines could not be saved. Check free space.
        </StatusBanner>
      )}
      {/* Not when lines were lost: those may be the problems. */}
      {available && !linesLost && lines.length === 0 && (
        <EmptyState
          icon={problemsOnly ? Success : Activity}
          title={problemsOnly ? "No problems" : "Nothing logged yet."}
        />
      )}
      {lines.length > 0 && (
        <div className="flex flex-col items-center gap-4">
          <ul
            ref={listRef}
            aria-label="Log"
            className="border-border divide-border w-full divide-y overflow-hidden rounded-xl border"
          >
            {lines.map((line) => (
              // Focusable from code only, for `useFocusFirstNew`. The ring is
              // inset because the card clips at its edge.
              <li
                key={line.id}
                tabIndex={-1}
                className="focus-ring flex flex-col gap-1 px-4 py-2 ring-inset"
              >
                <LogLine line={line} />
              </li>
            ))}
          </ul>
          {log.hasNextPage && (
            <ShowMore
              noun="lines"
              size="default"
              disabled={log.isRefetching}
              read={() => log.fetchNextPage({ throwOnError: true })}
              onRead={expectMore}
            />
          )}
        </div>
      )}
    </>
  );
}

/** One record: its level, time and logger, then its text as it was written. */
function LogLine({ line }: Readonly<{ line: ActivityLogLine }>) {
  const [open, setOpen] = useState(false);
  const metaId = useId();
  const textId = useId();
  const level = LEVELS[line.level];
  const all = line.text.split("\n");
  const long = all.length > OPEN_LINES;
  // The last line of a traceback is the exception and its reason. The "…" says
  // lines are left out between the two.
  const text = long && !open ? `${all[0]}\n…\n${all.at(-1)}` : line.text;
  return (
    <>
      <p
        id={metaId}
        className="text-muted-foreground text-xs wrap-anywhere tabular-nums"
      >
        <span className={level.tone}>{level.word}</span>
        {SEGMENT_SEP}
        <time dateTime={line.at} className="whitespace-nowrap">
          {lineTime(line.at)}
        </time>
        {SEGMENT_SEP}
        {line.logger}
      </p>
      {long && (
        // Above what it opens, so "Hide" does not pull a long text from under
        // the reader. As the successes' "Show" on the history: `xs`, the caret
        // at 16px, pulled out by its own padding so the words start at the
        // text's edge, and the line's tone, since a ghost button sets none.
        <div className="text-muted-foreground flex">
          <Button
            variant="ghost"
            size="xs"
            aria-expanded={open}
            aria-controls={textId}
            aria-describedby={metaId}
            className="-ml-1.5"
            onClick={() => setOpen(!open)}
          >
            {open ? "Hide" : `Show all (${countText(all.length)} lines)`}
            <Expand
              aria-hidden="true"
              className={cn("size-4 transition-transform", open && "rotate-180")}
            />
          </Button>
        </div>
      )}
      <p
        id={textId}
        className="font-mono text-xs wrap-anywhere whitespace-pre-wrap"
      >
        {text}
      </p>
    </>
  );
}

/** Three lines, each its small line and its text. */
function LogBones() {
  return (
    <PageSkeleton announce="Loading the log…">
      <div className="divide-border divide-y overflow-hidden rounded-xl border">
        {[0, 1, 2].map((bone) => (
          <div key={bone} className="flex flex-col gap-1 px-4 py-2">
            <Skeleton className="h-4 w-1/3" />
            <Skeleton className="h-4 w-3/4" />
          </div>
        ))}
      </div>
    </PageSkeleton>
  );
}
