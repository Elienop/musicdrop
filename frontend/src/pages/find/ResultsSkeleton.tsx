import { Skeleton } from "@/components/ui/skeleton";

/** The bordered list Find music's results and yubal's downloads both sit in. */
export const LIST_CLASS = "border-border divide-border divide-y overflow-hidden rounded-xl border";

/** Bones for a list of compact rows (AlbumRow's shape: a cover, a title line
 * and a subtitle line), for the search results and the Downloads list alike.
 * Its own module because both the page and the Downloads list import it, and
 * the page already imports the Downloads list. */
export function ResultsSkeleton({ rows }: Readonly<{ rows: number }>) {
  return (
    <div className={LIST_CLASS}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-center gap-3 px-4 py-3">
          <Skeleton className="size-10 shrink-0" />
          <div className="flex min-w-0 flex-1 flex-col gap-2">
            <Skeleton className="h-4 w-1/2" />
            <Skeleton className="h-3 w-1/3" />
          </div>
        </div>
      ))}
    </div>
  );
}
