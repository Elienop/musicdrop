import { useMutation } from "@tanstack/react-query";
import { type ReactNode, type Ref, useId, useState } from "react";
import { Link } from "react-router";

import {
  type ActivityItem,
  type ActivityRun,
  useReadLonger,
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
  statusNote,
  statusWords,
} from "@/pages/settings/activity/activityWords";
import { useFocusFirstNew } from "@/pages/settings/activity/useFocusFirstNew";

/** Problems a job shows at first. The server sends more of them with the job. */
const FIRST_PROBLEMS = 10;
/** Problems a press adds: about one screen. */
const MORE_PROBLEMS = 20;
/** Successes shown at first, and added per press. */
const LINES = 50;

/** How one result looks. The words beside it always say the same. */
const LOOKS: ReadonlyMap<string, { icon: AppIcon; tone: string }> = new Map([
  ["ok", { icon: Success, tone: "text-muted-foreground" }],
  ["attention", { icon: Warning, tone: "text-warning" }],
  ["failed", { icon: ErrorIcon, tone: "text-destructive" }],
]);
/** For a result this version does not know, and for an album still being filed
 * or never confirmed: the server lists that one with the successes, and a check
 * mark would call it imported. */
const PLAIN_LOOK = { icon: Info, tone: "text-muted-foreground" };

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
  return (
    <GlyphRow icon={Disconnected} iconClassName="text-destructive">
      <TwoEnds
        start={
          <>
            <bdi>{item.label}</bdi>
            {connectionWords(item.status)}
            <span className="text-muted-foreground">
              {item.detail !== null && (
                <>
                  {SEGMENT_SEP}
                  <bdi>{item.detail}</bdi>
                </>
              )}
              {item.hits > 1 && `${SEGMENT_SEP}${countText(item.hits)} times`}
            </span>
          </>
        }
        end={<ConnectionTime item={item} />}
      />
    </GlyphRow>
  );
}

/** A stored text, here and everywhere on this page, sits in its own `<bdi>`: a
 * right-to-left name or a bare override character in it cannot reorder our
 * words beside it. Not a full guarantee: a text that carries an isolate closer
 * (U+2069) before an override breaks out and can garble the rest of its line.
 *
 * An album still in the library is a link to it. `item_id` never is one: the
 * server does not check it, and another track may have that id by now. */
function ItemLabel({ item }: Readonly<{ item: ActivityItem }>) {
  if (item.album_id === null) return <bdi>{item.label}</bdi>;
  return (
    <Link
      to={`/albums/${item.album_id}`}
      className="focus-ring rounded-sm hover:underline"
    >
      <bdi>{item.label}</bdi>
    </Link>
  );
}

function ItemLine({
  item,
  running,
}: Readonly<{ item: ActivityItem; running: boolean }>) {
  const look =
    item.status === "importing" ? PLAIN_LOOK : LOOKS.get(item.result);
  const { icon, tone } = look ?? PLAIN_LOOK;
  const success = item.result === "ok";
  const note = statusNote(item.status);
  // A success stays on one line. A problem's reason can be a whole sentence
  // with a path in it, so it gets the full width under the name.
  return (
    <GlyphRow icon={icon} iconClassName={tone}>
      <TwoEnds
        start={<ItemLabel item={item} />}
        end={
          <span className={tone}>
            {statusWords(item.status, { running })}
            {success && item.detail !== null && (
              <>
                {SEGMENT_SEP}
                <bdi>{item.detail}</bdi>
              </>
            )}
          </span>
        }
      />
      {!success && (note !== null || item.detail !== null) && (
        <p className="text-muted-foreground text-sm">
          {note}
          {note !== null && item.detail !== null && " "}
          {item.detail !== null && <bdi>{item.detail}</bdi>}
        </p>
      )}
    </GlyphRow>
  );
}

function ItemList({
  label,
  items,
  running,
  ref,
}: Readonly<{
  label: string;
  items: readonly ActivityItem[];
  running: boolean;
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
            <ItemLine item={item} running={running} />
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * "Show more (70 left)", named for what it adds. Without `left` it is "Show
 * older", for a list whose length the server does not say.
 *
 * It reads the longer list first and only then calls `onRead`, so a read that
 * fails changes nothing on screen: the rows, this button and the focus on it
 * stay, and a line says so. Pressing again is the retry. While it reads, a
 * press does nothing and the button stays focusable.
 *
 * The line never moves the button: the page's own (`default`) is centred, so
 * the line goes under it; a job's (`sm`) is at the left, so it goes beside it.
 *
 * `onRead` is for a list that grows only when told to. One that grows with the
 * read itself is ready for it in `read`, which gets the pressed button too.
 *
 * Give it another `key` when the list it belongs to becomes another view:
 * TanStack drops `onRead` once this is unmounted, and a late answer must not
 * bring the old view back.
 */
export function ShowMore({
  noun,
  left,
  size,
  disabled = false,
  read,
  onRead,
}: Readonly<{
  noun: string;
  left?: number;
  size: "default" | "sm";
  /** Not now: the rows on screen are still another view's, and so is `left`, or
   * the list is being read again. */
  disabled?: boolean;
  read: (button: HTMLElement) => Promise<unknown>;
  onRead?: (button: HTMLElement) => void;
}>) {
  const reading = useMutation({
    mutationFn: (button: HTMLElement) => read(button),
  });
  const busy = disabled || reading.isPending;
  const words = left === undefined ? "Show older" : "Show more";
  const count = left === undefined ? "" : ` (${countText(left)} left)`;
  return (
    <div
      className={cn(
        "flex items-center gap-x-3 gap-y-2",
        size === "default" ? "flex-col" : "flex-wrap",
      )}
    >
      <Button
        variant="outline"
        size={size}
        aria-label={`${words} ${noun}${count}`}
        aria-disabled={busy || undefined}
        className="aria-disabled:opacity-50"
        onClick={(event) => {
          if (busy) return;
          reading.mutate(event.currentTarget, {
            onSuccess: (_, button) => onRead?.(button),
          });
        }}
      >
        {`${words}${count}`}
      </Button>
      {reading.isError && (
        <p role="alert" className="text-destructive text-sm">
          Couldn’t load more.
        </p>
      )}
    </div>
  );
}

/** A job's problems: the first ten are always open, and "Show more" reads the
 * longer list from the server, also when its rows came with the job. Those rows
 * stand in if that list is lost later, when its last read fails as the job ends. */
export function RunProblems({ run }: Readonly<{ run: ActivityRun }>) {
  const [limit, setLimit] = useState(FIRST_PROBLEMS);
  const readLonger = useReadLonger();
  const running = run.outcome === "running";
  const longer = limit > FIRST_PROBLEMS;
  const query = useRunItems(run.id, {
    result: "problem",
    limit,
    enabled: longer,
    running,
  });
  const items =
    (longer ? query.data?.rows : undefined) ?? run.problems.slice(0, limit);
  const { listRef, expectMore } = useFocusFirstNew(items.length);
  // The list's own total once it is read: the job's can be one read ahead of
  // these rows, and would offer a row that is not there yet.
  const total = query.data?.total ?? run.problem_total;
  const left = total - items.length;
  const next = items.length + MORE_PROBLEMS;

  if (items.length === 0) return null;
  return (
    <>
      <ItemList
        label="Problems"
        items={items}
        running={running}
        ref={listRef}
      />
      {left > 0 && (
        <GlyphRow>
          <ShowMore
            noun="problems"
            left={left}
            size="sm"
            read={() =>
              readLonger.items(run.id, {
                result: "problem",
                limit: next,
                running,
              })
            }
            onRead={(button) => {
              expectMore(button);
              setLimit(next);
            }}
          />
        </GlyphRow>
      )}
    </>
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

/** Albums a job that ended accepted and never confirmed. */
function unconfirmedCount(run: ActivityRun): number {
  return run.outcome === "running" ? 0 : (run.counts.importing ?? 0);
}

/** What "Problems only" keeps of the successes line: "1 album not confirmed".
 * An interrupted import may have nothing else to show. */
export function RunUnconfirmed({ run }: Readonly<{ run: ActivityRun }>) {
  const importing = unconfirmedCount(run);
  if (importing === 0) return null;
  return (
    <GlyphRow icon={PLAIN_LOOK.icon} iconClassName={PLAIN_LOOK.tone}>
      <p className="text-muted-foreground tabular-nums">
        {foldedLine({ importing })}
      </p>
    </GlyphRow>
  );
}

/** A job's successes in one quiet line, with its plain totals. "Show" reads and
 * lists them, fifty at a time. */
export function RunSuccesses({ run }: Readonly<{ run: ActivityRun }>) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(LINES);
  const listId = useId();
  const readLonger = useReadLonger();
  const running = run.outcome === "running";
  const query = useRunItems(run.id, {
    result: "ok",
    limit,
    enabled: open,
    running,
  });
  const items = query.data?.rows ?? [];
  const { listRef, expectMore } = useFocusFirstNew(items.length);

  // All that came with the job, not only the ones on screen.
  const problems = new Set(run.problems.map((item) => item.status));
  const line = foldedLine(run.counts, problems, { running });
  const name = foldedName(run.counts, problems, { running });
  const look =
    unconfirmedCount(run) > 0
      ? PLAIN_LOOK
      : { icon: Success, tone: "text-success" };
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
        <GlyphRow className="text-muted-foreground">Nothing listed</GlyphRow>
      );
    }
    const left = query.data.total - items.length;
    return (
      <>
        <ItemList
          label={name}
          items={items}
          running={running}
          ref={listRef}
        />
        {left > 0 && (
          <GlyphRow>
            <ShowMore
              noun={lineNoun(run.kind)}
              left={left}
              size="sm"
              read={() =>
                readLonger.items(run.id, {
                  result: "ok",
                  limit: limit + LINES,
                  running,
                })
              }
              onRead={(button) => {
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
      <GlyphRow icon={look.icon} iconClassName={look.tone}>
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
