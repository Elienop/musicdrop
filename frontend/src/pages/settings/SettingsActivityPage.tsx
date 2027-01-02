import { useSearchParams } from "react-router";

import {
  useActivityRuns,
  useActivitySummary,
  useReadLonger,
} from "@/api/useActivityHistory";
import { Activity, Success, Warning } from "@/components/icons";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { StatusBanner } from "@/components/system/StatusBanner";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ActivitySummary,
  ActivitySummaryBones,
} from "@/pages/settings/activity/ActivitySummary";
import { LogView } from "@/pages/settings/activity/LogView";
import { ProblemsSwitch } from "@/pages/settings/activity/ProblemsSwitch";
import { ShowMore } from "@/pages/settings/activity/RunItems";
import { RunSection } from "@/pages/settings/activity/RunSection";
import { useFocusFirstNew } from "@/pages/settings/activity/useFocusFirstNew";

/** Jobs shown at first and added per press. */
const JOBS = 30;

/** `?shown=` as a whole number of pages: 30 for anything that is not a count. */
function toShown(value: string | null): number {
  const count = Number(value);
  if (!Number.isSafeInteger(count) || count <= JOBS) return JOBS;
  return Math.ceil(count / JOBS) * JOBS;
}

const VIEWS = [
  { value: "history", label: "History" },
  { value: "log", label: "Log" },
];

/**
 * Settings → Activity: what every job did, newest first, its first problems
 * open; or, with `?view=log`, what MusicDrop wrote to its log.
 *
 * Only the view on screen reads anything, so the Log works while the history
 * cannot be opened.
 */
export function SettingsActivityPage() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "log" ? "log" : "history";

  function showView(next: string) {
    if (next === view) return;
    // Pushed, so Back returns to the other view. `shown` counts jobs, and the
    // view starts at its top.
    setParams((was) => {
      const copy = new URLSearchParams(was);
      if (next === "log") copy.set("view", "log");
      else copy.delete("view");
      copy.delete("shown");
      return copy;
    });
  }

  return (
    <section aria-label="Activity" className="flex flex-col gap-6">
      {/* By the section's own width, not by what fits: the two lines differ in
          length, and the switch must not move when it is pressed. */}
      <div className="@container">
        <div className="flex flex-col gap-3 @lg:flex-row @lg:items-start @lg:justify-between">
          <div className="flex min-w-0 flex-col gap-1">
            <h2 className="text-lg font-semibold">Activity</h2>
            <p className="text-muted-foreground text-sm">
              {view === "log"
                ? "What MusicDrop wrote to its log, newest first."
                : "What each job did, kept for 90 days."}
            </p>
          </div>
          <SegmentedControl
            aria-label="View"
            options={VIEWS}
            value={view}
            onChange={showView}
          />
        </div>
      </div>
      {view === "log" ? <LogView /> : <History />}
    </section>
  );
}

/**
 * The figures, the switch and the jobs.
 *
 * Which jobs are shown lives in the URL (`problems=1`, `shown=60`; the default
 * is a clean one), so a reload or a shared link shows the same view. The entry
 * is REPLACED, unlike the Review page's filters: these change one list in place,
 * and Back should leave the page rather than undo one press at a time.
 */
function History() {
  const [params, setParams] = useSearchParams();
  const problemsOnly = params.get("problems") === "1";
  const shown = toShown(params.get("shown"));

  const list = useActivityRuns({ limit: shown, problemsOnly });
  const runs = list.data?.rows ?? [];
  const running = runs.some((run) => run.outcome === "running");
  const summary = useActivitySummary({ running });
  const readLonger = useReadLonger();
  const { listRef, expectMore } = useFocusFirstNew(runs.length);

  function setView(next: { problemsOnly: boolean; shown: number }) {
    setParams(
      (was) => {
        const copy = new URLSearchParams(was);
        if (next.problemsOnly) copy.set("problems", "1");
        else copy.delete("problems");
        if (next.shown > JOBS) copy.set("shown", String(next.shown));
        else copy.delete("shown");
        return copy;
      },
      { replace: true },
    );
  }

  /** The other view starts at its top. */
  function showProblems(on: boolean) {
    if (on !== problemsOnly) setView({ problemsOnly: on, shown: JOBS });
  }

  if (summary.isPending || list.isPending) return <HistoryBones />;
  // A failed background read keeps what is on screen; only a first read that
  // failed has nothing to show. `available` comes first: with the history
  // unusable the list is empty too, and that is not the reason.
  if (summary.data === undefined) {
    return (
      <LoadFailed
        onRetry={() => {
          void summary.refetch();
          void list.refetch();
        }}
      />
    );
  }
  if (!summary.data.available) {
    return (
      <StatusBanner tone="warning" icon={Warning}>
        <span className="wrap-anywhere">
          History is unavailable. Check MUSICDROP_ACTIVITY_DIR.
        </span>
      </StatusBanner>
    );
  }

  function renderList() {
    if (list.data === undefined) {
      return <LoadFailed onRetry={() => void list.refetch()} />;
    }
    if (runs.length === 0) {
      // Still the other view's answer: say nothing about this one yet.
      if (list.isPlaceholderData) return <ListBones />;
      return problemsOnly ? (
        <EmptyState icon={Success} title="No problems" />
      ) : (
        <EmptyState icon={Activity} title="Jobs show up here once they run." />
      );
    }
    const left = list.data.total - runs.length;
    return (
      <div className="flex flex-col items-center gap-4">
        {/* `@container`: the settings rail takes a good part of a tablet's
            width, so the lines follow the list's own, not the window's. */}
        <ul
          ref={listRef}
          aria-label="Jobs"
          className="border-border divide-border @container w-full divide-y overflow-hidden rounded-xl border"
        >
          {runs.map((run) => (
            <li key={run.id}>
              <RunSection run={run} problemsOnly={problemsOnly} />
            </li>
          ))}
        </ul>
        {left > 0 && (
          <ShowMore
            key={String(problemsOnly)}
            noun="jobs"
            left={left}
            size="default"
            disabled={list.isPlaceholderData}
            read={() => readLonger.runs({ limit: shown + JOBS, problemsOnly })}
            onRead={(button) => {
              expectMore(button);
              setView({ problemsOnly, shown: shown + JOBS });
            }}
          />
        )}
      </div>
    );
  }

  return (
    <>
      <ActivitySummary
        figures={summary.data}
        onShowProblems={() => showProblems(true)}
      />
      <div className="flex flex-col gap-3">
        {(problemsOnly || runs.length > 0) && (
          <ProblemsSwitch checked={problemsOnly} onChange={showProblems} />
        )}
        {renderList()}
      </div>
    </>
  );
}

function LoadFailed({ onRetry }: Readonly<{ onRetry: () => void }>) {
  return (
    <ErrorState
      variant="inline"
      message="Couldn’t load activity."
      onRetry={onRetry}
    />
  );
}

/** Three jobs, each its header line and one line under it. */
function ListBones() {
  return (
    <div className="divide-border divide-y overflow-hidden rounded-xl border">
      {[0, 1, 2].map((bone) => (
        <div key={bone} className="flex flex-col gap-3 px-4 py-3">
          <Skeleton className="h-5 w-1/2" />
          <Skeleton className="h-4 w-1/3" />
        </div>
      ))}
    </div>
  );
}

function HistoryBones() {
  return (
    <PageSkeleton announce="Loading activity…">
      <ActivitySummaryBones />
      <div className="flex flex-col gap-3">
        {/* The switch's row: as tall as the switch and its label. */}
        <Skeleton className="h-5 w-32" />
        <ListBones />
      </div>
    </PageSkeleton>
  );
}
