import { type ReactNode, type Ref, useId, useState } from "react";
import { Link } from "react-router";

import {
  type ActivityItem,
  type ActivityRun,
  useRunItems,
} from "@/api/useActivityHistory";
import {
  type AppIcon,
  Disconnected,
  Error as ErrorIcon,
  Expand,
  Info,
  Success,
  Warning,
} from "@/components/icons";
import { ErrorState } from "@/components/system/ErrorState";
import { PageSkeleton } from "@/components/system/PageSkeleton";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import { clockTime } from "@/pages/settings/activity/activityTime";
import {
  connectionWords,
  countText,
  foldedLine,
  foldedName,
  lineNoun,
  statusWords,
} from "@/pages/settings/activity/activityWords";
import { useFocusFirstNew } from "@/pages/settings/activity/useFocusFirstNew";

/** Lines shown at first and added per press. Also how many problems the server
 * sends along with a job. */
const LINES = 50;

/** How one result looks. The words beside it always say the same. */
const LOOKS: ReadonlyMap<string, { icon: AppIcon; tone: string }> = new Map([
  ["ok", { icon: Success, tone: "text-muted-foreground" }],
  ["attention", { icon: Warning, tone: "text-warning" }],
  ["failed", { icon: ErrorIcon, tone: "text-destructive" }],
]);
const UNKNOWN_LOOK = { icon: Info, tone: "text-muted-foreground" };

/**
 * One row of a job's entry: a glyph, then the text. The job's header uses the
 * same two columns, so every line of an entry starts at one left edge.
 *
 * The text column is `minmax(0, 1fr)` and wraps anywhere, so neither a long path
 * nor an unbroken name can push the page sideways.
 */
export function GlyphRow({
  icon: Icon,
  iconClassName,
  className,
  children,
}: Readonly<{
  icon?: AppIcon;
  iconClassName?: string;
  className?: string;
  children: ReactNode;
}>) {
  return (
    <div
      className={cn(
        "grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-3 px-4 py-2 text-sm",
        className,
      )}
    >
      {/* One line box tall, so the glyph centres on the first line. */}
      <span className="flex h-lh items-center justify-center">
        {Icon !== undefined && (
          <Icon aria-hidden="true" className={cn("size-4", iconClassName)} />
        )}
      </span>
      <div className="wrap-anywhere">{children}</div>
    </div>
  );
}

/** Two texts on one line with room for both, else one above the other. The
 * second keeps its width: squeezed, `wrap-anywhere` would break it per letter. */
function TwoEnds({
  start,
  end,
}: Readonly<{ start: ReactNode; end: ReactNode }>) {
  return (
    <div className="flex flex-col gap-x-6 @lg:flex-row @lg:justify-between">
      <div className="min-w-0 @lg:flex-1">{start}</div>
      <div className="shrink-0 @lg:max-w-1/2 @lg:text-right">{end}</div>
    </div>
  );
}

/** When a service first did not answer, and when it last did not. */
function ConnectionTime({ item }: Readonly<{ item: ActivityItem }>) {
  const first = clockTime(item.at);
  const last = item.last_at === null ? first : clockTime(item.last_at);
  return (
    <span className="text-muted-foreground text-xs tabular-nums">
      <time dateTime={item.at}>{first}</time>
      {item.last_at !== null && last !== first && (
        <>
          {" to "}
          <time dateTime={item.last_at}>{last}</time>
        </>
      )}
    </span>
  );
}

function ConnectionLine({ item }: Readonly<{ item: ActivityItem }>) {
  const secondary = [
    item.detail,
    item.hits > 1 ? `${countText(item.hits)} times` : null,
  ].filter((part) => part !== null);
  return (
    <GlyphRow icon={Disconnected} iconClassName="text-destructive">
      <TwoEnds
        start={
          <>
            {connectionWords(item.label, item.status)}
            {secondary.length > 0 && (
              <span className="text-muted-foreground">
                {`${SEGMENT_SEP}${secondary.join(SEGMENT_SEP)}`}
              </span>
            )}
          </>
        }
        end={<ConnectionTime item={item} />}
      />
    </GlyphRow>
  );
}

/** An album still in the library is a link to it. `item_id` never is one: the
 * server does not check it, and another track may have that id by now. */
function ItemLabel({ item }: Readonly<{ item: ActivityItem }>) {
  if (item.album_id === null) return item.label;
  return (
    <Link
      to={`/albums/${item.album_id}`}
      className="focus-ring rounded-sm hover:underline"
    >
      {item.label}
    </Link>
  );
}

function ItemLine({ item }: Readonly<{ item: ActivityItem }>) {
  const { icon, tone } = LOOKS.get(item.result) ?? UNKNOWN_LOOK;
  const success = item.result === "ok";
  // A success stays on one line. A problem's reason can be a whole sentence
  // with a path in it, so it gets the full width under the name.
  return (
    <GlyphRow icon={icon} iconClassName={tone}>
      <TwoEnds
        start={<ItemLabel item={item} />}
        end={
          <span className={tone}>
            {statusWords(item.status)}
            {success && item.detail !== null && `${SEGMENT_SEP}${item.detail}`}
          </span>
        }
      />
      {!success && item.detail !== null && (
        <p className="text-muted-foreground text-xs">{item.detail}</p>
      )}
    </GlyphRow>
  );
}

function ItemList({
  label,
  items,
  ref,
}: Readonly<{
  label: string;
  items: readonly ActivityItem[];
  ref: Ref<HTMLUListElement>;
}>) {
  return (
    <ul ref={ref} aria-label={label}>
      {items.map((item) => (
        // Focusable from code only, for `useFocusFirstNew`. The ring is inset
        // because the card clips at its edge.
        <li key={item.id} tabIndex={-1} className="focus-ring ring-inset">
          {item.kind === "connection" ? (
            <ConnectionLine item={item} />
          ) : (
            <ItemLine item={item} />
          )}
        </li>
      ))}
    </ul>
  );
}

/** "Show more (70 left)", named for what it adds. Pressed again while the rows
 * are on their way it does nothing, and it stays focusable. */
export function ShowMore({
  noun,
  left,
  pending,
  onPress,
}: Readonly<{
  noun: string;
  left: number;
  pending: boolean;
  onPress: (button: HTMLElement) => void;
}>) {
  return (
    <Button
      variant="outline"
      size="sm"
      aria-label={`Show more ${noun} (${countText(left)} left)`}
      aria-disabled={pending || undefined}
      className="aria-disabled:opacity-50"
      onClick={(event) => {
        if (!pending) onPress(event.currentTarget);
      }}
    >
      {`Show more (${countText(left)} left)`}
    </Button>
  );
}

function LoadFailed({ onRetry }: Readonly<{ onRetry: () => void }>) {
  return (
    <div className="px-4 py-2">
      <ErrorState
        variant="inline"
        message="Couldn’t load the list."
        onRetry={onRetry}
      />
    </div>
  );
}

/** A job's problems, always open. The first fifty come with the job; only
 * "Show more" asks for the rest. */
export function RunProblems({ run }: Readonly<{ run: ActivityRun }>) {
  const [limit, setLimit] = useState(LINES);
  const longer = limit > LINES;
  const query = useRunItems(run.id, {
    result: "problem",
    limit,
    enabled: longer,
    running: run.outcome === "running",
  });
  const items = (longer ? query.data?.rows : undefined) ?? run.problems;
  const { listRef, expectMore } = useFocusFirstNew(items.length);
  const failed = longer && query.isError && query.data === undefined;
  const left = run.problem_total - items.length;

  if (items.length === 0) return null;
  return (
    <>
      <ItemList label="Problems" items={items} ref={listRef} />
      {failed && <LoadFailed onRetry={() => void query.refetch()} />}
      {!failed && left > 0 && (
        <GlyphRow>
          <ShowMore
            noun="problems"
            left={left}
            pending={longer && (query.isPending || query.isPlaceholderData)}
            onPress={(button) => {
              expectMore(button);
              setLimit(items.length + LINES);
            }}
          />
        </GlyphRow>
      )}
    </>
  );
}

/** A job's successes in one quiet line, with its plain totals. "Show" reads and
 * lists them, fifty at a time. */
export function RunSuccesses({ run }: Readonly<{ run: ActivityRun }>) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(LINES);
  const listId = useId();
  const query = useRunItems(run.id, {
    result: "ok",
    limit,
    enabled: open,
    running: run.outcome === "running",
  });
  const items = query.data?.rows ?? [];
  const { listRef, expectMore } = useFocusFirstNew(items.length);

  const problems = new Set(run.problems.map((item) => item.status));
  const line = foldedLine(run.counts, problems);
  const name = foldedName(run.counts, problems);
  if (line === "") return null;

  function renderList() {
    if (query.data === undefined) {
      if (query.isError) {
        return <LoadFailed onRetry={() => void query.refetch()} />;
      }
      return (
        <PageSkeleton announce="Loading the list…">
          {[0, 1, 2].map((bone) => (
            <GlyphRow key={bone}>
              <div className="flex h-5 items-center">
                <Skeleton className="h-3.5 w-1/2" />
              </div>
            </GlyphRow>
          ))}
        </PageSkeleton>
      );
    }
    if (items.length === 0) {
      return (
        <GlyphRow className="text-muted-foreground">Nothing listed.</GlyphRow>
      );
    }
    const left = query.data.total - items.length;
    return (
      <>
        <ItemList label={name} items={items} ref={listRef} />
        {left > 0 && (
          <GlyphRow>
            <ShowMore
              noun={lineNoun(run.kind)}
              left={left}
              pending={query.isPlaceholderData}
              onPress={(button) => {
                expectMore(button);
                setLimit(limit + LINES);
              }}
            />
          </GlyphRow>
        )}
      </>
    );
  }

  return (
    <>
      <GlyphRow icon={Success} iconClassName="text-success">
        <div className="text-muted-foreground flex items-start justify-between gap-3">
          <p className="min-w-0 tabular-nums">{line}</p>
          {name !== "" && (
            // The Tracks disclosure of Find music: `xs`, the caret at 16px, and
            // pulled out by its own padding so the caret ends on the edge.
            <Button
              variant="ghost"
              size="xs"
              aria-expanded={open}
              aria-controls={listId}
              aria-label={`${open ? "Hide" : "Show"} ${name}`}
              className="-my-0.5 -mr-1.5"
              onClick={() => setOpen(!open)}
            >
              {open ? "Hide" : "Show"}
              <Expand
                aria-hidden="true"
                className={cn(
                  "size-4 transition-transform",
                  open && "rotate-180",
                )}
              />
            </Button>
          )}
        </div>
      </GlyphRow>
      <div id={listId}>{open && renderList()}</div>
    </>
  );
}
