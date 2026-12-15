import { type ReactNode, useId, useState } from "react";

import type { SoulseekPerson, useSoulseekSearch } from "@/api/useSoulseek";
import { FindMusic, Search, Spinner } from "@/components/icons";
import { EmptyState } from "@/components/system/EmptyState";
import { ErrorState } from "@/components/system/ErrorState";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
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
 * waits for Search rather than asking the network on its own.
 *
 * A search run again keeps its old answer on screen under the "Searching"
 * line, and a failure of that run keeps it under the failure line. */
export function SoulseekResults({
  q,
  search,
  onRetry,
}: Readonly<{
  q: string;
  search: ReturnType<typeof useSoulseekSearch>;
  onRetry: () => void;
}>) {
  if (q.length === 0) {
    return (
      <EmptyState icon={FindMusic} title="Search Soulseek" body="Find music people share." />
    );
  }
  let status: ReactNode = null;
  if (search.isFetching) status = <SearchingLine />;
  else if (search.isError) {
    status = <ErrorState variant="inline" message={search.error.message} onRetry={onRetry} />;
  }
  if (search.data === undefined) {
    if (status !== null) {
      return (
        <div className="flex flex-col gap-4">
          {status}
          {search.isFetching && <CardBones />}
        </div>
      );
    }
    return (
      <EmptyState icon={Search} title="Search Soulseek" body={`Press Search to look for “${q}”.`} />
    );
  }
  return (
    <div className="flex flex-col gap-4">
      {status}
      {search.data.people.length === 0 ? (
        <EmptyState icon={Search} title={`No results for “${q}”`} body="Try a different term." />
      ) : (
        // A new query starts with no ticks, five cards and the default view.
        <PeopleList key={q} people={search.data.people} />
      )}
    </div>
  );
}

/** One short line while slskd searches: it takes up to about 20 seconds. */
function SearchingLine() {
  return (
    <output className="text-muted-foreground flex items-center gap-2 text-sm">
      <Spinner className="size-4 shrink-0 animate-spin" aria-hidden="true" />
      Searching Soulseek. This can take up to 20 seconds.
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
 */
function PeopleList({ people }: Readonly<{ people: readonly SoulseekPerson[] }>) {
  const [sort, setSort] = useState<SoulseekSort>("speed");
  const [hideNoFreeSlot, setHideNoFreeSlot] = useState(true);
  const [folded, setFolded] = useState(false);
  const [shown, setShown] = useState(PAGE_SIZE);
  const [ticks, setTicks] = useState<ReadonlyMap<string, ReadonlySet<string>>>(new Map());
  const hideId = useId();
  const foldId = useId();

  const arranged = arrangePeople(people, sort, hideNoFreeSlot);
  const remaining = arranged.length - shown;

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
        <SegmentedControl
          aria-label="Sort by"
          options={SORTS}
          value={sort}
          onChange={(value) => setSort(value === "queue" ? "queue" : "speed")}
        />
        <div className="flex items-center gap-2">
          <Switch id={hideId} checked={hideNoFreeSlot} onCheckedChange={setHideNoFreeSlot} />
          <label htmlFor={hideId} className="text-sm">
            Hide people with no free slot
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
        <ul className="flex flex-col gap-4">
          {arranged.slice(0, shown).map((person) => (
            <li key={person.username}>
              <SoulseekPersonCard
                person={person}
                folded={folded}
                ticked={ticks.get(person.username) ?? EMPTY}
                onTick={(keys, on) => tick(person.username, keys, on)}
              />
            </li>
          ))}
        </ul>
      )}
      {/* Stays once everyone is shown (slskd's page does the same), so the
          press that shows the last cards does not drop keyboard focus. */}
      {arranged.length > PAGE_SIZE && (
        <Button
          variant="outline"
          onClick={() => {
            if (remaining > 0) setShown((was) => was + PAGE_SIZE);
          }}
          aria-disabled={remaining <= 0 || undefined}
          className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
        >
          {remaining > 0 ? `Show more (${remaining} left)` : "Everyone is shown"}
        </Button>
      )}
    </div>
  );
}

const EMPTY: ReadonlySet<string> = new Set();
