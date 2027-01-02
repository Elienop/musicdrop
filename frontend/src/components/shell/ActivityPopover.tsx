// frontend/src/components/shell/ActivityPopover.tsx
//
// The topbar activity entry point (spec §2) — replaces the three deleted
// app-wide banners as the ONE place running/failed/done jobs surface.
// Finished rows (done or failed) persist here with an explicit dismiss (✕),
// never as permanent chrome. "See all" opens the history of every job
// (Settings → Activity). Stop actions are deliberately absent in Phase 2:
// the stop mutations stay on their settings panels until Phase 3, so
// JobProgress's onStop simply isn't passed.
import { useRef, useState } from "react";
import { Link } from "react-router";

import { useActivity, useActivityDismissals } from "@/api/useActivity";
import { Activity, Close } from "@/components/icons";
import { JobProgress } from "@/components/system/JobProgress";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function ActivityButton() {
  const { rows, runningCount } = useActivity();
  const { dismiss } = useActivityDismissals();
  // Controlled so a row's "View" deep link closes the popover as it
  // navigates (same posture as the mobile drawer) — otherwise it lingers
  // over the new page.
  const [open, setOpen] = useState(false);
  const popoverRef = useRef<HTMLDivElement>(null);

  function dismissRow(id: string, clickCount: number) {
    const popover = popoverRef.current;
    // The pressed button leaves with its row, which would drop focus to the
    // page body. The popover takes it, not the next row's button: a held Enter
    // would then clear every row.
    popover?.focus({ preventScroll: true });
    // Without the bottom row the popover is shorter, so the second click of a
    // double-click would land on the page under it. Hold the height for a
    // second, longer than the usual 500 ms double-click. A key press is 0.
    // `?.`: jsdom has no `animate`, and a missing hold must not stop a dismiss.
    if (popover && clickCount > 0) {
      const height = `${popover.offsetHeight}px`;
      popover.animate?.({ minHeight: [height, height] }, 1000);
    }
    dismiss(id);
  }

  // The icon-action dialect: tooltip text === aria-label, and the label
  // carries the live count so hover/SR get the same information as the
  // corner badge.
  const label =
    runningCount > 0 ? `Activity (${runningCount} running)` : "Activity";

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="icon-xl"
              aria-label={label}
              className="focus-ring text-muted-foreground hover:text-foreground relative"
            >
              {/* Same scale as the detail-rail icon actions: 56px hit area,
                  40px thin glyph. */}
              <Activity
                weight="thin"
                aria-hidden="true"
                className={cn(
                  "size-10",
                  runningCount > 0 && "motion-safe:animate-pulse",
                )}
              />
              {runningCount > 0 && (
                <span
                  aria-hidden="true"
                  className="bg-primary text-primary-foreground absolute top-1 right-1 flex size-4 items-center justify-center rounded-full text-[10px] font-semibold tabular-nums"
                >
                  {runningCount}
                </span>
              )}
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
      <PopoverContent
        ref={popoverRef}
        // The popover takes focus on open and after a dismiss, and Radix names
        // the dialog only from a PopoverTitle, which this one has not got.
        aria-label="Activity"
        align="end"
        // 16px: the topbar's own side padding on a phone. Radix reports the
        // width left inside it, so the popover narrows below 416px of viewport.
        collisionPadding={16}
        className="w-96 max-w-(--radix-popover-content-available-width)"
        // Radix would focus the first dismiss button (it skips links), which
        // opens that button's tooltip every time the popover opens.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          popoverRef.current?.focus({ preventScroll: true });
        }}
        onClickCapture={(event) => {
          // A dismissed row's neighbour moves up under the pointer, so the
          // second click of a double-click would land on that row's dismiss
          // button or "View" link. `detail` is the click count; a key press
          // is 0. Both calls: the button needs the stop, the link the prevent.
          // The second press has already focused that button, so the popover
          // takes focus back: Enter must not dismiss the row that moved up.
          if (event.detail > 1) {
            event.preventDefault();
            event.stopPropagation();
            popoverRef.current?.focus({ preventScroll: true });
            return;
          }
          // A row's "View" link navigates — close alongside it.
          if ((event.target as HTMLElement).closest("a") !== null) {
            setOpen(false);
          }
        }}
      >
        {rows.length === 0 ? (
          <p className="text-muted-foreground px-4 py-6 text-center text-sm">
            Nothing running.
          </p>
        ) : (
          <ul className="divide-border divide-y">
            {rows.map((row) => (
              <li key={row.id} className="flex items-start">
                <div className="min-w-0 flex-1">
                  <JobProgress
                    label={row.label}
                    scope={row.scope}
                    state={row.state}
                    progress={row.progress}
                    counts={row.countsText}
                    href={row.href}
                  />
                </div>
                {row.state !== "running" && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        aria-label={`Dismiss ${row.label}`}
                        // Centres on the status/View line of a row with a scope
                        // line, which every finished row has: 12 + 36/2 - 24/2.
                        className="mt-4.5 mr-2 shrink-0"
                        onClick={(event) => dismissRow(row.id, event.detail)}
                      >
                        {/* The button keeps its icon-xs box; only the glyph moves
                            to the spec's inline 16 step. Owner's call 2026-09-20:
                            `icon-xs` carries `[&_svg:not([class*='size-'])]:size-3`,
                            so an unsized glyph renders 12px, where Phosphor light
                            (12 of 256 units) is a 0.563px sub-pixel stroke. */}
                        <Close aria-hidden="true" className="size-4" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>{`Dismiss ${row.label}`}</TooltipContent>
                  </Tooltip>
                )}
              </li>
            ))}
          </ul>
        )}
        <div className="border-t p-2">
          <Button variant="ghost" size="sm" className="w-full" asChild>
            <Link to="/settings/activity" aria-label="See all activity">
              See all
            </Link>
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
