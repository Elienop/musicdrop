import type { YoutubeMusicAlbumTrack, YubalLive, YubalTotals } from "@/api/useYubal";
import { SEGMENT_SEP } from "@/lib/format";

/** What an album track shows while yubal works on the album. `null` is no mark. */
export type TrackMark = "downloaded" | "already_there" | "failed" | "downloading" | "up_next";

/**
 * Lays yubal's live tracks onto the album's tracks from YouTube Music, one mark
 * per album track, in album order.
 *
 * A live track lands on the first album track with the SAME title at or after
 * the last one that matched, so a later live track never marks an earlier album
 * track and two tracks with one title each get their own. A live track that
 * matches nothing marks nothing and leaves the others as they are: the match
 * rests on yubal's titles equalling YouTube Music's (measured 2026-12-10 on the
 * owner's three album downloads), and when they do not, no mark is better than
 * a wrong one.
 *
 * `outcome: null` is the track yubal is on now. "Up next" is said only where
 * we know where yubal is: the LAST live track matched an album track (whether
 * yubal is on it or has just ended it), yubal has not started every track it
 * said it would (`total`), and it is not `importing` (finishing). Then it is the
 * first available album track after that match. When the last live track
 * matched nothing, the track after the last match may be the very one being
 * downloaded under another title, so no row reads "Up next".
 * `live: null` (the log could not be read) marks nothing.
 */
export function trackMarks(
  tracks: readonly Pick<YoutubeMusicAlbumTrack, "title" | "available">[],
  live: YubalLive | null,
  { importing }: Readonly<{ importing: boolean }>,
): (TrackMark | null)[] {
  const marks: (TrackMark | null)[] = tracks.map(() => null);
  if (live === null) return marks;

  let from = 0;
  let lastMatched = false;
  for (const started of live.tracks) {
    const at = tracks.findIndex((track, i) => i >= from && track.title === started.title);
    lastMatched = at !== -1;
    if (at === -1) continue;
    marks[at] = started.outcome ?? "downloading";
    from = at + 1;
  }

  const allStarted = live.total !== null && live.tracks.length >= live.total;
  if (lastMatched && !allStarted && !importing) {
    const next = tracks.findIndex((track, i) => i >= from && track.available);
    if (next !== -1) marks[next] = "up_next";
  }
  return marks;
}

/** "Track 3 of 8": which track yubal is on, from `live`. Null when it has not
 * started one, did not say how many, or is downloading a single track. */
export function currentTrackLine(live: YubalLive | null): string | null {
  const total = live?.total ?? null;
  const on = live?.tracks.length ?? 0;
  if (total === null || total <= 1 || on === 0) return null;
  return `Track ${Math.min(on, total)} of ${total}`;
}

/** yubal's totals in words, zero counts left out: "8 downloaded · 2 already
 * there · 1 failed". Null when there is nothing worth a line: no counts, or only
 * "1 downloaded", which the row's "Done" already says. */
export function totalsLine(totals: YubalTotals | null): string | null {
  if (totals === null) return null;
  const { downloaded, already_there, skipped, failed } = totals;
  if (downloaded === 1 && already_there === 0 && skipped === 0 && failed === 0) return null;
  const parts = [
    downloaded > 0 ? `${downloaded} downloaded` : null,
    already_there > 0 ? `${already_there} already there` : null,
    skipped > 0 ? `${skipped} skipped` : null,
    failed > 0 ? `${failed} failed` : null,
  ].filter((part): part is string => part !== null);
  return parts.length > 0 ? parts.join(SEGMENT_SEP) : null;
}
