import { useId, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { SoulseekPerson, useSoulseekSearch } from "@/api/useSoulseek";
import { FindMusic, Search, Spinner } from "@/components/icons";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import { SoulseekPersonCard } from "@/pages/find/SoulseekPersonCard";
import { arrangePeople, PAGE_SIZE, type SoulseekSort } from "@/pages/find/soulseekFiles";

const SORTS = [
  { value: "speed", label: "Upload speed" },
  { value: "queue", label: "Queue" },
];

/** What the Soulseek side shows under the search box: a prompt before the
 * first search, "Searching" while one runs (2 to 20 s), the failure line with
 * Retry, nothing found, or the people who answered.
 *
 * A search runs only on the owner's act (`useRunSoulseekSearch`), so a query
 * in the address that this session never searched (a reload, a pasted link)
 * waits for Search rather than asking the network on its own. While Search
 * cannot send (`ready` false: slskd not set up, not connected, or its
 * connection still being read) the prompt does not invite a press; the
 * connection line above says why.
 *
 * A search run again keeps its old answer on screen, unmoved: the "Searching"
 * line shows only while there is no answer yet, and a re-run is said by the
 * Search button's spinner and, unseen, by the same line. A failure of that run
 * keeps the answer under the failure line. */
export function SoulseekResults({
  q,
  search,
  ready,
  onRetry,
}: Readonly<{
  q: string;
  search: ReturnType<typeof useSoulseekSearch>;
  ready: boolean;
  onRetry: () => void;
}>) {
  return (
    <div className="flex flex-col gap-4">
      {/* Always mounted, here, in every state: a live region mounted together
          with its text is often not read, and the spinner and the bones are
          hidden from screen readers. Out of the flow (`sr-only`) whenever it
          is not the visible line, so it adds no gap. */}
      <SearchingLine
        searching={search.isFetching}
        visible={search.isFetching && search.data === undefined}
      />
      <ResultsBody q={q} search={search} ready={ready} onRetry={onRetry} />
    </div>
  );
}

function ResultsBody({
  q,
  search,
  ready,
  onRetry,
}: Readonly<{
  q: string;
  search: ReturnType<typeof useSoulseekSearch>;
  ready: boolean;
  onRetry: () => void;
}>) {
  const prompt = <EmptyState icon={FindMusic} title="Search Soulseek" body="Find music people share." />;
  if (q.length === 0) return prompt;
  const failure =
    !search.isFetching && search.isError ? (
      <ErrorState variant="inline" message={search.error.message} onRetry={onRetry} />
    ) : null;
  if (search.data === undefined) {
    if (search.isFetching) return <CardBones />;
    if (failure !== null) return failure;
    if (!ready) return prompt;
    return (
      <EmptyState icon={Search} title="Search Soulseek" body={`Press Search to look for “${q}”.`} />
    );
  }
  return (
    <>
      {failure}
      {search.data.people.length === 0 ? (
        <EmptyState icon={Search} title={`No results for “${q}”`} body="Try a different term." />
      ) : (
        // A new query starts with no ticks, no folder reads, five cards and
        // the default view.
        <PeopleList key={q} q={q} people={search.data.people} />
      )}
    </>
  );
}

/** Whether the results open with the Sort row: an answer with people in it,
 * and no failure line above it (`ResultsBody`'s `failure`). The Downloads
 * label beside the results lines up with that row at xl
 * (`SoulseekDownloads`). */
export function opensWithSortRow(q: string, search: ReturnType<typeof useSoulseekSearch>): boolean {
  const failure = !search.isFetching && search.isError;
  return q.length > 0 && !failure && (search.data?.people.length ?? 0) > 0;
}

/** One short line while slskd searches (up to about 20 seconds): seen while
 * there is no answer yet, and only heard while a re-run keeps one on screen. */
function SearchingLine({ searching, visible }: Readonly<{ searching: boolean; visible: boolean }>) {
  return (
    <output
      className={cn(
        "text-muted-foreground flex items-center gap-2 text-sm",
        !visible && "sr-only",
      )}
    >
      {searching && (
        <>
          <Spinner className="size-4 shrink-0 animate-spin" aria-hidden="true" />
          Searching Soulseek, up to 20 seconds…
        </>
      )}
    </output>
  );
}

function CardBones() {
  return (
    <div className="flex flex-col gap-4" aria-hidden="true">
      {[0, 1].map((bone) => (
        <div key={bone} className="flex flex-col gap-3 rounded-xl border p-4">
          <Skeleton className="h-4 w-40" />
          <Skeleton className="h-3 w-64 max-w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ))}
    </div>
  );
}

/**
 * The people who answered, as slskd's page lists them: sort by upload speed
 * or queue, hide people with no free slot (on by default: the owner's rule,
 * where slskd's own page starts with it off), fold every card to its header,
 * and five cards at a time.
 *
 * The ticks are kept here, per person, so a card that sorting, hiding or the
 * five-card window takes off screen has them when it comes back.
 *
 * "Show more" moves keyboard focus to the first card it adds (its name), so
 * focus stays on screen and Tab goes on through the new cards in order; the
 * button itself goes once everyone is shown, with focus already past it.
 */
function PeopleList({
  q,
  people,
}: Readonly<{ q: string; people: readonly SoulseekPerson[] }>) {
  const [sort, setSort] = useState<SoulseekSort>("speed");
  const [hideNoFreeSlot, setHideNoFreeSlot] = useState(true);
  const [folded, setFolded] = useState(false);
  const [shown, setShown] = useState(PAGE_SIZE);
  const [ticks, setTicks] = useState<ReadonlyMap<string, ReadonlySet<string>>>(new Map());
  const hideId = useId();
  const foldId = useId();
  const listRef = useRef<HTMLUListElement>(null);

  const arranged = arrangePeople(people, sort, hideNoFreeSlot);
  const remaining = arranged.length - shown;
  // Everyone the switch can hide, hidden or not: the cards alone never say
  // how many people answered without a free slot.
  const noFreeSlot = people.filter((person) => !person.free_slot).length;

  function showMore() {
    const first = shown;
    // Rendered now, so the first new card's name exists to take focus;
    // focusing it also scrolls it into view.
    flushSync(() => setShown(first + PAGE_SIZE));
    listRef.current?.children[first]?.querySelector<HTMLElement>("h2 button")?.focus();
  }

  function tick(username: string, keys: readonly string[], on: boolean) {
    setTicks((was) => {
      const next = new Set(was.get(username));
      for (const key of keys) {
        if (on) next.add(key);
        else next.delete(key);
      }
      return new Map(was).set(username, next);
    });
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        {/* The words beside the control say what it does: two options next
            to two switches read like a filter. The group keeps its own name
            (`aria-label`), so the visible words are not read twice. */}
        <div className="flex items-center gap-2">
          <span className="text-muted-foreground text-sm" aria-hidden="true">
            Sort by
          </span>
          <SegmentedControl
            aria-label="Sort by"
            options={SORTS}
            value={sort}
            onChange={(value) => setSort(value === "queue" ? "queue" : "speed")}
          />
        </div>
        <div className="flex items-center gap-2">
          <Switch id={hideId} checked={hideNoFreeSlot} onCheckedChange={setHideNoFreeSlot} />
          <label htmlFor={hideId} className="text-sm">
            {noFreeSlot > 0
              ? `Hide people with no free slot (${noFreeSlot})`
              : "Hide people with no free slot"}
          </label>
        </div>
        <div className="flex items-center gap-2">
          <Switch id={foldId} checked={folded} onCheckedChange={setFolded} />
          <label htmlFor={foldId} className="text-sm">
            Fold results
          </label>
        </div>
      </div>
      {arranged.length === 0 ? (
        <p className="text-muted-foreground text-sm">No one who answered has a free slot.</p>
      ) : (
        <ul ref={listRef} className="flex flex-col gap-4">
          {arranged.slice(0, shown).map((person) => (
            <li key={person.username}>
              <SoulseekPersonCard
                q={q}
                person={person}
                folded={folded}
                ticked={ticks.get(person.username) ?? EMPTY}
                onTick={(keys, on) => tick(person.username, keys, on)}
              />
            </li>
          ))}
        </ul>
      )}
      {remaining > 0 && (
        <Button variant="outline" onClick={showMore}>
          {`Show more (${remaining} left)`}
        </Button>
      )}
    </div>
  );
}

const EMPTY: ReadonlySet<string> = new Set();
