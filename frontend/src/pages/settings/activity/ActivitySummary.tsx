import type { ReactNode } from "react";
import { Link } from "react-router";

import type { ActivitySummary as Figures } from "@/api/useActivityHistory";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { countText } from "@/pages/settings/activity/activityWords";

/** Three across, and one under the other only where five digits would not fit:
 * at 18rem a tile has 74px for text and "20,000" is 71px wide (measured). On a
 * 375px phone the list is 327px, a tile's text box 87px, and "125,000" 84px;
 * that is why the padding and the gap start one step down. The list's own width
 * decides, as the settings rail narrows it on a tablet too. */
function FigureGrid({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <div className="@container">
      <div className="grid grid-cols-1 gap-2 @min-[18rem]:grid-cols-3 @sm:gap-3">
        {children}
      </div>
    </div>
  );
}

/** A figure's box, shared with its loading bone. */
const FIGURE_BOX = "flex flex-col items-start rounded-xl p-2 @sm:p-3";

const FIGURE_CLASS = cn(
  FIGURE_BOX,
  "focus-ring bg-muted/50 hover:bg-surface-hover text-left transition-colors",
);

const FAILED = { label: "Failed", span: "Last 24 hours" };
const WAITING = { label: "Waiting for review", span: "Now" };
const CONNECTIONS = { label: "Connection problems", span: "Last 24 hours" };

/** The number first, so the three line up when a label wraps on a phone. */
function Figure({
  value,
  label,
  span,
  tone,
  children,
}: Readonly<{
  value: number;
  label: string;
  span: string;
  /** The number's colour, unless it is zero. */
  tone: string;
  children?: ReactNode;
}>) {
  return (
    <>
      <span
        className={cn(
          "text-2xl font-semibold tracking-tight tabular-nums",
          value > 0 && tone,
        )}
      >
        {countText(value)}
      </span>{" "}
      <span className="text-muted-foreground text-sm">{label}</span>{" "}
      <span className="text-muted-foreground mt-auto text-xs">{span}</span>{" "}
      {children}
    </>
  );
}

/** What needs the owner, above the list: two figures that turn on "Problems
 * only", and the way to the review queue. */
export function ActivitySummary({
  figures,
  onShowProblems,
}: Readonly<{ figures: Figures; onShowProblems: () => void }>) {
  const problems = [
    { ...FAILED, value: figures.failed_24h },
    { ...CONNECTIONS, value: figures.connection_problems_24h },
  ].map(({ label, span, value }) => (
    <button
      key={label}
      type="button"
      className={FIGURE_CLASS}
      onClick={onShowProblems}
    >
      <Figure value={value} label={label} span={span} tone="text-destructive">
        <span className="sr-only">Show problems only</span>
      </Figure>
    </button>
  ));
  return (
    <FigureGrid>
      {problems[0]}
      <Link to="/review" className={FIGURE_CLASS}>
        <Figure
          {...WAITING}
          value={figures.waiting_for_review}
          tone="text-warning"
        />
      </Link>
      {problems[1]}
    </FigureGrid>
  );
}

/** The figures while they load. Each bone holds the loaded tile's own lines,
 * unseen, so it is as tall as the tile at every width, wrapped labels too. */
export function ActivitySummaryBones() {
  return (
    <FigureGrid>
      {[FAILED, WAITING, CONNECTIONS].map((figure) => (
        <Skeleton
          key={figure.label}
          className={cn(FIGURE_BOX, "*:invisible")}
        >
          <Figure {...figure} value={0} tone="" />
        </Skeleton>
      ))}
    </FigureGrid>
  );
}
