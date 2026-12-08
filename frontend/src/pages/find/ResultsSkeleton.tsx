import { Skeleton } from "@/components/ui/skeleton";

/** The bordered list Find music's results and yubal's downloads both sit in. */
export const LIST_CLASS = "border-border divide-border divide-y overflow-hidden rounded-xl border";

/** Bones for a list of compact rows (AlbumRow's shape: a cover, a title line
 * and a subtitle line), for the search results and the Downloads list alike.
 * Its own module because both the page and the Downloads list import it, and
 * the page already imports the Downloads list.
 *
 * Each bone sits in a line box the height of the real text line it stands
 * for (24 px for the title, 20 px for each line under it), so a skeleton row
 * is exactly as tall as the AlbumRow that replaces it and the list does not
 * jump when results land. AlbumRow's own container query decides the third
 * line: below 18rem of text column it stacks subtitle and meta on lines of
 * their own (88 px total), at 18rem or wider they share one line (68 px).
 * `action` stands in for a row's Add button: without it the skeleton's text
 * column is a button wider, crosses 18rem at a narrower viewport, and showed
 * 68 px rows where results then landed at 88 px (measured at 440 and 480 px).
 * The Downloads list has no button, so it leaves `action` off. */
export function ResultsSkeleton({
  rows,
  action = false,
}: Readonly<{ rows: number; action?: boolean }>) {
  return (
    <div className={LIST_CLASS}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-center gap-3 px-4 py-3">
          <Skeleton className="size-10 shrink-0" />
          <div className="@container/rowtext flex min-w-0 flex-1 flex-col">
            <div className="flex h-6 items-center">
              <Skeleton className="h-4 w-1/2" />
            </div>
            <div className="flex h-5 items-center">
              <Skeleton className="h-3 w-1/3" />
            </div>
            {/* Hidden, not just empty, at wide widths: an empty h-5 box
                would keep the third line's height the real row does not have. */}
            <div className="flex h-5 items-center @min-[18rem]/rowtext:hidden">
              <Skeleton className="h-3 w-1/5" />
            </div>
          </div>
          {/* The small Button's height; 68 px against Add's measured 69. */}
          {action && <Skeleton className="h-8 w-17 shrink-0" />}
        </div>
      ))}
    </div>
  );
}
