import { Link } from "react-router";

import {
  type SoulseekStatus,
  useSetSoulseekConnection,
  type useSoulseekConnection,
} from "@/api/useSoulseek";
import { Error as ErrorIcon, Info, Online, Spinner, UpNext } from "@/components/icons";
import { StatusBanner } from "@/components/system/StatusBanner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** The line a Search button blocked by the connection points at. */
export const SOULSEEK_STATUS_ID = "find-soulseek-status";

const LINE: Record<Exclude<SoulseekStatus, "not_set_up">, string> = {
  connected: "Connected to Soulseek.",
  connecting: "Connecting to Soulseek…",
  disconnected: "Not connected to Soulseek. Connect to search.",
};

const ICON = { connected: Online, connecting: UpNext, disconnected: Info } as const;

/**
 * The Soulseek side's first line: whether slskd is connected to Soulseek, with
 * Connect or Disconnect beside it, or where to set slskd up.
 *
 * Nothing here connects slskd but the button. It is one element in every
 * state, so its label can change from Connect to Disconnect under keyboard
 * focus without dropping it; while its request runs it is `aria-disabled`, not
 * `disabled`, for the same reason. A refusal (the API key may not connect)
 * is the route's own line, under the banner.
 */
export function SoulseekConnectionLine({
  connection,
}: Readonly<{ connection: ReturnType<typeof useSoulseekConnection> }>) {
  const change = useSetSoulseekConnection();

  if (connection.isError) {
    return (
      <StatusBanner
        tone="destructive"
        icon={ErrorIcon}
        action={
          <Button variant="outline" size="sm" onClick={() => void connection.refetch()}>
            Retry
          </Button>
        }
      >
        <p id={SOULSEEK_STATUS_ID}>{connection.error.message}</p>
      </StatusBanner>
    );
  }
  if (connection.isPending) {
    // PageSkeleton's shape, with the id on the spoken line: a blocked Search
    // points at it meanwhile. 58 px, the banner's own height (its 32 px
    // button, `p-3` and a 1 px border), so the search box does not move when
    // the line lands.
    return (
      <>
        <output id={SOULSEEK_STATUS_ID} className="sr-only block">
          Checking slskd…
        </output>
        <Skeleton className="h-14.5 rounded-xl" aria-hidden="true" />
      </>
    );
  }

  const status = connection.data;
  if (status === "not_set_up") {
    return (
      <StatusBanner tone="neutral" icon={Info}>
        <p id={SOULSEEK_STATUS_ID}>
          To search Soulseek, set up slskd in{" "}
          <Link to="/settings/sources" className="text-foreground focus-ring rounded-sm underline">
            Settings → Sources
          </Link>
          .
        </p>
      </StatusBanner>
    );
  }

  const connect = status === "disconnected";
  function handleClick() {
    // An aria-disabled button still takes Enter and Space.
    if (change.isPending) return;
    change.mutate(connect);
  }

  return (
    <div className="flex flex-col gap-2">
      <StatusBanner
        tone="neutral"
        icon={ICON[status]}
        action={
          <Button
            variant="outline"
            size="sm"
            onClick={handleClick}
            aria-disabled={change.isPending || undefined}
            className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
          >
            {change.isPending && <Spinner className="animate-spin" aria-hidden="true" />}
            {connect ? "Connect" : "Disconnect"}
          </Button>
        }
      >
        <p id={SOULSEEK_STATUS_ID}>{LINE[status]}</p>
      </StatusBanner>
      {/* Only while the press it answers still makes sense: a Connect refused
          while disconnected, a Disconnect refused while connected. If slskd
          got there some other way, the old refusal would contradict the line
          above. */}
      {change.isError && change.variables === connect && (
        <p role="alert" className="text-destructive text-sm">
          {change.error.message}
        </p>
      )}
    </div>
  );
}
