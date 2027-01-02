import type { ReactNode } from "react";

import type { ActivityItem, ActivityRun } from "@/api/useActivityHistory";
import {
  Activity,
  type AppIcon,
  Cover,
  Disconnected,
  Downloads,
  Error as ErrorIcon,
  Folder,
  Lyrics,
  Playlists,
  Reorganize,
  Review,
  Storage,
} from "@/components/icons";
import { formatTimestamp, plural, SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import { elapsed, startedLabel } from "@/pages/settings/activity/activityTime";
import {
  connectionWords,
  countText,
  foldedLine,
  outcomeWord,
  runTitle,
  triggerWord,
} from "@/pages/settings/activity/activityWords";
import {
  GlyphRow,
  RunProblems,
  RunSuccesses,
  RunUnconfirmed,
} from "@/pages/settings/activity/RunItems";

const RUN_ICONS: ReadonlyMap<string, AppIcon> = new Map([
  ["import", Folder],
  ["sweep", Folder],
  ["inbox", Downloads],
  ["review", Review],
  ["lyrics", Lyrics],
  ["artist_art", Cover],
  ["reorganize", Reorganize],
  ["disk_sync", Storage],
  ["plex_sync", Playlists],
  ["connection", Disconnected],
]);

const OUTCOME_TONES: ReadonlyMap<string, string> = new Map([
  ["failed", "text-destructive"],
  // Cut off by a restart, which nobody chose. "Stopped" is the owner's choice
  // and "Running" is muted as in the popover, so neither has a tone.
  ["interrupted", "text-warning"],
]);

/** The tinted line that opens a job's entry. Its facts sit at the right when
 * the list is wide enough, and on a second line when it is not. */
function RunHeader({
  icon,
  iconClassName,
  title,
  rest,
  facts,
}: Readonly<{
  icon: AppIcon;
  iconClassName: string;
  title: ReactNode;
  rest: ReactNode;
  facts: ReactNode;
}>) {
  return (
    <GlyphRow
      icon={icon}
      iconClassName={cn("size-5", iconClassName)}
      className="bg-muted/50 py-3"
    >
      <div className="flex flex-col gap-x-6 gap-y-0.5 @2xl:flex-row @2xl:items-baseline @2xl:justify-between">
        {/* Focusable from code only, for `useFocusFirstNew`. */}
        <h3 tabIndex={-1} className="focus-ring min-w-0 rounded-sm @2xl:flex-1">
          <span className="font-medium">{title}</span>
          {rest}
        </h3>
        <p className="text-muted-foreground shrink-0 text-xs tabular-nums @2xl:max-w-1/2 @2xl:text-right">
          {facts}
        </p>
      </div>
    </GlyphRow>
  );
}

function StartTime({ run }: Readonly<{ run: ActivityRun }>) {
  return (
    <time
      dateTime={run.started_at}
      title={formatTimestamp(run.started_at)}
      className="whitespace-nowrap"
    >
      {startedLabel(run.started_at)}
    </time>
  );
}

/** How the job ended, how many problems it had, when it ran and for how long. */
function RunFacts({ run }: Readonly<{ run: ActivityRun }>) {
  const ended = outcomeWord(run.outcome);
  const trigger = triggerWord(run.trigger);
  return (
    <>
      {ended !== null && (
        <>
          <span className={OUTCOME_TONES.get(run.outcome)}>{ended}</span>
          {SEGMENT_SEP}
        </>
      )}
      {run.problem_total > 0 &&
        `${countText(run.problem_total)} ${plural(run.problem_total, "problem")}${SEGMENT_SEP}`}
      {trigger !== null && `${trigger}${SEGMENT_SEP}`}
      <StartTime run={run} />
      {run.finished_at !== null &&
        `${SEGMENT_SEP}${elapsed(run.started_at, run.finished_at)}`}
    </>
  );
}

/** Whether a job that ended has nothing to report. "Failed" in the header is a
 * report, and an interrupted job may have left work half done without one line
 * saying so: both show their header only. */
function isBlank(run: ActivityRun): boolean {
  return (
    run.outcome !== "running" &&
    run.outcome !== "failed" &&
    run.outcome !== "interrupted" &&
    run.error === null &&
    run.problem_total === 0 &&
    run.unlisted === 0 &&
    foldedLine(run.counts) === ""
  );
}

/** A request to a service that failed while the owner did something by hand. There is no
 * job around it, so the whole entry is its one line. */
function ConnectionRun({
  run,
  problem,
}: Readonly<{ run: ActivityRun; problem: ActivityItem }>) {
  const reason = problem.detail ?? run.error;
  return (
    <RunHeader
      icon={Disconnected}
      iconClassName="text-destructive"
      title={<bdi>{run.subject}</bdi>}
      rest={
        <>
          {SEGMENT_SEP}
          <bdi>{problem.label}</bdi>
          {connectionWords(problem.status)}
          {reason !== null && (
            <>
              {SEGMENT_SEP}
              <bdi className="text-muted-foreground">{reason}</bdi>
            </>
          )}
        </>
      }
      facts={<StartTime run={run} />}
    />
  );
}

/** One job: its header, its error if it failed as a whole, its first problems open,
 * and its successes folded into one line. `problemsOnly` leaves that line out,
 * but for the albums nothing confirmed. */
export function RunSection({
  run,
  problemsOnly,
}: Readonly<{ run: ActivityRun; problemsOnly: boolean }>) {
  const [problem] = run.problems;
  if (run.kind === "connection" && problem !== undefined) {
    return <ConnectionRun run={run} problem={problem} />;
  }
  return (
    <>
      <RunHeader
        icon={RUN_ICONS.get(run.kind) ?? Activity}
        iconClassName="text-muted-foreground"
        title={runTitle(run.kind)}
        rest={
          run.subject !== "" && (
            <>
              {SEGMENT_SEP}
              <bdi>{run.subject}</bdi>
            </>
          )
        }
        facts={<RunFacts run={run} />}
      />
      {run.error !== null && (
        <GlyphRow icon={ErrorIcon} iconClassName="text-destructive">
          <p className="text-destructive">
            <bdi>{run.error}</bdi>
          </p>
        </GlyphRow>
      )}
      <RunProblems run={run} />
      {problemsOnly ? <RunUnconfirmed run={run} /> : <RunSuccesses run={run} />}
      {isBlank(run) && (
        <GlyphRow>
          <p className="text-muted-foreground">Nothing to report</p>
        </GlyphRow>
      )}
      {/* Stays with "Problems only": what is not listed can be a problem. */}
      {run.unlisted > 0 && (
        <GlyphRow>
          <p className="text-muted-foreground">
            {`${countText(run.unlisted)} more not listed`}
          </p>
        </GlyphRow>
      )}
    </>
  );
}
