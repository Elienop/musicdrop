import { describe, expect, test } from "vitest";

import type { YubalLive } from "@/api/useYubal";
import { currentTrackLine, totalsLine, trackMarks } from "@/pages/find/downloadTracks";

type Outcome = YubalLive["tracks"][number]["outcome"];

function album(...titles: string[]) {
  return titles.map((title) => ({ title, available: true }));
}

function live(total: number | null, ...started: [string, Outcome][]): YubalLive {
  return {
    total,
    tracks: started.map(([title, outcome]) => ({ title, artist: "Royel Otis", outcome })),
  };
}

/** yubal is fetching or downloading, not finishing. */
const DOWNLOADING = { importing: false };

describe("trackMarks", () => {
  test("every live track lands on its album track, in order, and the next one is up next", () => {
    expect(
      trackMarks(
        album("A", "B", "C", "D", "E", "F"),
        live(6, ["A", "downloaded"], ["B", "already_there"], ["C", "failed"], ["D", null]),
        DOWNLOADING,
      ),
    ).toEqual(["downloaded", "already_there", "failed", "downloading", "up_next", null]);
  });

  test("a live title the album does not have marks nothing, and the rest still land", () => {
    expect(
      trackMarks(
        album("A", "B", "C"),
        live(4, ["A", "downloaded"], ["Bonus (Live)", "downloaded"], ["B", null]),
        DOWNLOADING,
      ),
    ).toEqual(["downloaded", "downloading", "up_next"]);
  });

  test("two tracks with one title each get their own mark", () => {
    expect(
      trackMarks(
        album("Intro", "Song", "Intro"),
        live(3, ["Intro", "downloaded"], ["Song", "downloaded"], ["Intro", null]),
        DOWNLOADING,
      ),
    ).toEqual(["downloaded", "downloaded", "downloading"]);
  });

  test("a later live track never marks an earlier album track", () => {
    // "A" again after "B": the album's only "A" is behind it, so it marks
    // nothing, and being the track yubal is on, it leaves nothing "Up next".
    expect(
      trackMarks(album("A", "B", "C"), live(3, ["B", "downloaded"], ["A", null]), DOWNLOADING),
    ).toEqual([null, "downloaded", null]);
  });

  test("live null marks nothing, not even up next", () => {
    expect(trackMarks(album("A", "B"), null, DOWNLOADING)).toEqual([null, null]);
  });

  test("no track started yet: nothing is up next, since nothing says where yubal is", () => {
    expect(trackMarks(album("A", "B"), live(null), DOWNLOADING)).toEqual([null, null]);
  });

  test("when the track yubal is on matches nothing, no row reads up next, and the matches keep their marks", () => {
    expect(
      trackMarks(
        album("A", "B", "C"),
        live(3, ["A", "downloaded"], ["B (Remix)", null]),
        DOWNLOADING,
      ),
    ).toEqual(["downloaded", null, null]);
  });

  test("between two tracks (the last one ended), up next stays on the next track", () => {
    expect(
      trackMarks(album("A", "B", "C"), live(3, ["A", "downloaded"], ["B", "failed"]), DOWNLOADING),
    ).toEqual(["downloaded", "failed", "up_next"]);
  });

  test("up next is the first AVAILABLE track yubal has not started", () => {
    const tracks = [
      { title: "A", available: true },
      { title: "Gone", available: false },
      { title: "C", available: true },
    ];
    expect(trackMarks(tracks, live(2, ["A", null]), DOWNLOADING)).toEqual([
      "downloading",
      null,
      "up_next",
    ]);
  });

  // yubal downloads `playlist.tracks`, which leaves greyed-out tracks out, so
  // it never starts one: a live title lands on the AVAILABLE track that shares
  // it, not on an unavailable one before it.
  test("a live track never lands on a track YouTube Music greys out", () => {
    const tracks = [
      { title: "Interlude", available: false },
      { title: "Interlude", available: true },
      { title: "Sonic Blue", available: true },
    ];
    expect(trackMarks(tracks, live(2, ["Interlude", null]), DOWNLOADING)).toEqual([
      null,
      "downloading",
      "up_next",
    ]);
  });

  test("nothing is up next while yubal is finishing (importing)", () => {
    expect(
      trackMarks(album("A", "B"), live(2, ["A", "downloaded"]), { importing: true }),
    ).toEqual(["downloaded", null]);
  });

  describe("a finished download", () => {
    const FINISHED = { importing: false, finished: true };

    test("keeps only Failed, and nothing is up next whatever total says", () => {
      expect(
        trackMarks(
          album("A", "B", "C", "D", "E"),
          live(5, ["A", "downloaded"], ["B", "failed"], ["C", "already_there"], ["D", "failed"]),
          FINISHED,
        ),
      ).toEqual([null, "failed", null, "failed", null]);
    });

    // The match runs on every live track, so a failed track that shares its
    // title with an earlier downloaded one lands on its own row, not the first.
    test("a failed track lands on its own row when an earlier one shares its title", () => {
      expect(
        trackMarks(
          album("Intro", "Song", "Intro"),
          live(3, ["Intro", "downloaded"], ["Song", "downloaded"], ["Intro", "failed"]),
          FINISHED,
        ),
      ).toEqual([null, null, "failed"]);
    });

    test("with nothing failed, or no live, the list has no marks at all", () => {
      expect(
        trackMarks(album("A", "B"), live(2, ["A", "downloaded"], ["B", "already_there"]), FINISHED),
      ).toBeNull();
      expect(trackMarks(album("A", "B"), null, FINISHED)).toBeNull();
    });
  });

  test("nothing is up next once yubal has started every track it said it would", () => {
    // YouTube Music lists three; yubal downloads two.
    expect(
      trackMarks(
        album("A", "B", "C"),
        live(2, ["A", "downloaded"], ["B", "downloaded"]),
        DOWNLOADING,
      ),
    ).toEqual(["downloaded", "downloaded", null]);
  });
});

describe("currentTrackLine", () => {
  test("says which track yubal is on, out of how many", () => {
    expect(currentTrackLine(live(8, ["A", "downloaded"], ["B", "downloaded"], ["C", null]))).toBe(
      "Track 3 of 8",
    );
  });

  test("says nothing for one track, an unknown total, nothing started, or no live", () => {
    expect(currentTrackLine(live(1, ["A", null]))).toBeNull();
    expect(currentTrackLine(live(null, ["A", null]))).toBeNull();
    expect(currentTrackLine(live(8))).toBeNull();
    expect(currentTrackLine(null)).toBeNull();
  });
});

describe("totalsLine", () => {
  test("names each count that is not zero, in words", () => {
    expect(totalsLine({ downloaded: 8, already_there: 2, skipped: 0, failed: 1 })).toBe(
      // A count keeps its words: its spaces are no-break (written out here
      // so they are seen), as is SEGMENT_SEP's after each middot. A narrow
      // line breaks only before a middot.
      "8\u00a0downloaded ·\u00a02\u00a0already\u00a0there ·\u00a01\u00a0failed",
    );
    expect(totalsLine({ downloaded: 0, already_there: 0, skipped: 3, failed: 0 })).toBe(
      "3\u00a0skipped",
    );
  });

  test("a lone \"1 downloaded\" is what Done already says: no line", () => {
    expect(totalsLine({ downloaded: 1, already_there: 0, skipped: 0, failed: 0 })).toBeNull();
  });

  test("one song that was already there does get a line", () => {
    expect(totalsLine({ downloaded: 0, already_there: 1, skipped: 0, failed: 0 })).toBe(
      "1\u00a0already\u00a0there",
    );
  });

  test("no totals, or all zero, is no line", () => {
    expect(totalsLine(null)).toBeNull();
    expect(totalsLine({ downloaded: 0, already_there: 0, skipped: 0, failed: 0 })).toBeNull();
  });
});
