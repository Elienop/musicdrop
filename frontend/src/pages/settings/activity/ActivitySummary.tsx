import type { ReactNode } from "react";
import { Link } from "react-router";

import type { ActivitySummary as Figures } from "@/api/useActivityHistory";
import { cn } from "@/lib/utils";
import { countText } from "@/pages/settings/activity/activityWords";

/** The three figures' grid, shared with their loading bones. */
export const FIGURE_GRID = "grid grid-cols-3 gap-3";

const FIGURE_CLASS =
  "focus-ring bg-muted/50 hover:bg-surface-hover flex flex-col items-start rounded-lg p-3 text-left transition-colors";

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
      <span className="text-sm">{label}</span>{" "}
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
    { label: "Failed", value: figures.failed_24h },
    { label: "Connection problems", value: figures.connection_problems_24h },
  ].map(({ label, value }) => (
    <button
      key={label}
      type="button"
      className={FIGURE_CLASS}
      onClick={onShowProblems}
    >
      <Figure
        value={value}
        label={label}
        span="Last 24 hours"
        tone="text-destructive"
      >
        <span className="sr-only">Show problems only</span>
      </Figure>
    </button>
  ));
  return (
    <div className={FIGURE_GRID}>
      {problems[0]}
      <Link to="/review" className={FIGURE_CLASS}>
        <Figure
          value={figures.waiting_for_review}
          label="Waiting for review"
          span="Now"
          tone="text-warning"
        />
      </Link>
      {problems[1]}
    </div>
  );
}
