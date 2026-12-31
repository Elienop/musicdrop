import { useState } from "react";

import type { Track } from "@/api/useAlbum";
import { MarkFailedError, type InstrumentalMarkRequest } from "@/api/useMarkInstrumental";
import { Expand, More } from "@/components/icons";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

type OnMark = (request: InstrumentalMarkRequest) => void;

// Both menus keep their button enabled while a request runs and disable the
// ITEMS instead: Radix hands focus back to the button when the menu closes, and
// a disabled button cannot take it.
//
// Both also read what they offer once, when the menu opens. A closing menu is
// still on screen, and still takes a click, for its exit fade: with live items
// the answer would turn "Mark as instrumental" into "Not instrumental" under the
// pointer, and the second click of a double-click would undo the first.

/** The Lyrics cell of a track without lyrics text: the dash, or the lyrics icon
 * when a file beside the track holds them, that opens the one thing to do about
 * it. */
export function TrackInstrumentalMenu({
  track,
  instrumental,
  pending,
  onMark,
  children,
}: Readonly<{
  track: Track;
  instrumental: boolean;
  pending: boolean;
  onMark: OnMark;
  /** The cell's dash or icon. */
  children: React.ReactNode;
}>) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="xs"
          // Muted like the dash it replaces, so the title stays the row's
          // loudest thing. `text-sm` undoes `xs`'s `text-xs`, and `font-normal`
          // the `font-medium` every Button has: the dash has to match the "-" of
          // the Format and Length cells beside it.
          className="text-muted-foreground hover:text-foreground text-sm font-normal"
        >
          {children}
          <span className="sr-only">
            {instrumental ? (
              `${track.title} is instrumental`
            ) : (
              <>
                <span>{track.has_lyrics ? "Has lyrics" : "No lyrics"}</span> for {track.title}
              </>
            )}
          </span>
          {/* `size-4`: `xs` would draw it at 12px, where the app's light stroke
              is under a pixel (the note in ActivityPopover). */}
          <Expand className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <TrackItem
          instrumental={instrumental}
          pending={pending}
          onPick={(mark) => onMark({ instrumental: mark, track_ids: [track.id] })}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Mounted with the open menu, so the state is what the menu opened with. */
function TrackItem({
  instrumental,
  pending,
  onPick,
}: Readonly<{
  instrumental: boolean;
  pending: boolean;
  onPick: (mark: boolean) => void;
}>) {
  const [mark] = useState(!instrumental);
  return (
    <DropdownMenuItem disabled={pending} onSelect={() => onPick(mark)}>
      {mark ? "Mark as instrumental" : "Not instrumental"}
    </DropdownMenuItem>
  );
}

/** The album-wide twin, beside "Fetch missing lyrics". Render it only when one
 * of the two counts is above zero. */
export function AlbumInstrumentalMenu({
  missing,
  instrumental,
  disabled,
  onMark,
}: Readonly<{
  /** Tracks without lyrics and not instrumental. */
  missing: number;
  instrumental: number;
  /** A mark or a lyrics job is running, so the server would refuse. */
  disabled: boolean;
  onMark: OnMark;
}>) {
  const label = "More lyrics actions";
  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger asChild>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={label}
              className="text-muted-foreground hover:text-foreground"
            >
              <More aria-hidden="true" />
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
      {/* `max-w-64`: the second item's explanation wraps instead of making the
          menu wider than a 320px screen. */}
      <DropdownMenuContent align="end" className="max-w-64">
        <AlbumItems
          missing={missing}
          instrumental={instrumental}
          disabled={disabled}
          onMark={onMark}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function AlbumItems({
  missing,
  instrumental,
  disabled,
  onMark,
}: Readonly<{
  missing: number;
  instrumental: number;
  disabled: boolean;
  onMark: OnMark;
}>) {
  const [offered] = useState({ missing, instrumental });
  return (
    <>
      {offered.missing > 0 && (
        <DropdownMenuItem
          disabled={disabled}
          onSelect={() => onMark({ instrumental: true, track_ids: null })}
        >
          {offered.missing === 1
            ? "Mark 1 track as instrumental"
            : `Mark all ${offered.missing} as instrumental`}
        </DropdownMenuItem>
      )}
      {offered.instrumental > 0 && (
        <DropdownMenuItem
          disabled={disabled}
          onSelect={() => onMark({ instrumental: false, track_ids: null })}
          // Two lines, so the label and its explanation stack.
          className="flex-col items-start gap-0"
        >
          <span>Clear instrumental marks</span>{" "}
          <span className="text-muted-foreground text-xs">
            Includes marks set by a lyrics fetch
          </span>
        </DropdownMenuItem>
      )}
    </>
  );
}

/** What went wrong with the last mark, next to the control that sent it. Always
 * mounted: a live region has to exist before it is filled. `aria-live` is
 * spelled out although `<output>` implies it, because an open Radix menu puts
 * `aria-hidden` on everything but `[aria-live]` until its exit fade ends, and a
 * quick refusal lands before that. */
export function MarkError({ error }: Readonly<{ error: Error | null }>) {
  const recovery = error instanceof MarkFailedError ? error.recovery : null;
  return (
    <output
      aria-live="polite"
      // Out of flow while empty, so it adds no line and no flex gap.
      className={
        error
          ? "text-destructive block min-w-0 text-sm whitespace-normal wrap-anywhere"
          : "sr-only"
      }
    >
      {error?.message}
      {recovery !== null && <span className="mt-1 block">{recovery}</span>}
    </output>
  );
}
