import { describe, expect, test } from "vitest";

import type { SoulseekTransfer, SoulseekTransferFolder } from "@/api/useSoulseek";
import { SEGMENT_SEP as SEP } from "@/lib/format";
import {
  arrangeDownloads,
  endedAt,
  fileLine,
  folderKey,
  folderName,
  folderSummary,
  formatSpeed,
} from "@/pages/find/soulseekTransfers";

const NBSP = "\u00a0";

function transfer(
  state: SoulseekTransfer["state"],
  overrides: Partial<SoulseekTransfer> = {},
): SoulseekTransfer {
  return {
    id: "x",
    name: "01.mp3",
    size: 1_000_000,
    state,
    percent: 0,
    speed: 0,
    ended_at: null,
    ...overrides,
  };
}

test("a folder is named by the peer's full path, as slskd and the result cards show it", () => {
  // Two albums' "CD1" stay two names.
  expect(folderName(String.raw`share\Artist A\Album\CD1`)).toBe(String.raw`share\Artist A\Album\CD1`);
  expect(folderName(String.raw`share\Artist B\Album\CD1`)).toBe(String.raw`share\Artist B\Album\CD1`);
  expect(folderName("Album")).toBe("Album");
  expect(folderName("")).toBe("No folder");
});

test("a speed is bytes per second through the app's formatter", () => {
  expect(formatSpeed(1_234_567.8)).toBe("1.2 MB/s");
  expect(formatSpeed(512.4)).toBe("512 B/s");
  expect(formatSpeed(-1)).toBe("0 B/s");
});

test("a file's line: its state, and while downloading its percent, not the folder's speed", () => {
  expect(fileLine(transfer("queued"), false)).toBe("Queued");
  expect(fileLine(transfer("done", { percent: 100 }), false)).toBe("Done");
  expect(fileLine(transfer("downloading", { percent: 42.6, speed: 2_000_000 }), false)).toBe(
    `Downloading${SEP}43%`,
  );
  // Out-of-range percents are held to 0..100.
  expect(fileLine(transfer("downloading", { percent: 140 }), false)).toBe(`Downloading${SEP}100%`);
});

test("a finished folder keeps only what did not arrive", () => {
  expect(fileLine(transfer("done", { percent: 100 }), true)).toBeNull();
  expect(fileLine(transfer("failed"), true)).toBe("Failed");
  expect(fileLine(transfer("cancelled"), true)).toBe("Cancelled");
});

describe("a folder in one line", () => {
  // Each expected line as its segments: the summary joins them at the page's
  // separator, with every space inside a segment non-breaking.
  test.each([
    ["every file done", [transfer("done"), transfer("done")], "done", ["2 files"]],
    ["one file queued", [transfer("queued")], "queued", ["1 file"]],
    ["every file queued", [transfer("queued"), transfer("queued")], "queued", ["2 files"]],
    [
      "a peer sends one at a time",
      [transfer("downloading"), transfer("queued"), transfer("done")],
      "downloading",
      ["1 of 3 done"],
    ],
    // Between two files the next one reads queued for a moment: the word
    // holds, rather than flipping to Queued and back.
    ["between two files", [transfer("done"), transfer("queued")], "downloading", ["1 of 2 done"]],
    // Nothing has arrived: the rest still wait, however many were refused.
    [
      "waiting, after one failed",
      [transfer("failed"), transfer("queued")],
      "queued",
      ["0 of 2 done", "1 failed"],
    ],
    [
      "between two files, after one failed",
      [transfer("done"), transfer("failed"), transfer("queued")],
      "downloading",
      ["1 of 3 done", "1 failed"],
    ],
    [
      "waiting, after one was cancelled",
      [transfer("cancelled"), transfer("queued"), transfer("queued")],
      "queued",
      ["0 of 3 done", "1 cancelled"],
    ],
    // Finished: Done once anything arrived, as a finished YouTube Music
    // download with failed tracks reads; Failed only when nothing did.
    [
      "finished, some failed",
      [transfer("done"), transfer("failed"), transfer("cancelled")],
      "done",
      ["1 of 3", "1 failed", "1 cancelled"],
    ],
    [
      "finished, some cancelled",
      [transfer("done"), transfer("cancelled")],
      "done",
      ["1 of 2", "1 cancelled"],
    ],
    ["every file failed", [transfer("failed"), transfer("failed")], "failed", ["2 files"]],
    [
      "nothing arrived, some failed",
      [transfer("failed"), transfer("cancelled")],
      "failed",
      ["0 of 2 done", "1 failed", "1 cancelled"],
    ],
    ["every file cancelled", [transfer("cancelled")], "cancelled", ["1 file"]],
  ] as const)("%s", (_, files, state, segments) => {
    const summary = folderSummary(files);
    expect(summary.state).toBe(state);
    expect(summary.detail).toBe(segments.map((segment) => segment.replaceAll(" ", NBSP)).join(SEP));
  });

  test("a narrow line breaks only between segments", () => {
    const { detail } = folderSummary([transfer("done"), transfer("failed"), transfer("queued")]);
    expect(detail).toBe(`1\u00a0of\u00a03\u00a0done${SEP}1\u00a0failed`);
    // The only ordinary space is the one before each separator's middot.
    expect(detail.split(" ")).toEqual(["1\u00a0of\u00a03\u00a0done", "·\u00a01\u00a0failed"]);
  });

  test("a count past a thousand reads with a separator", () => {
    expect(folderSummary(Array.from({ length: 1200 }, () => transfer("done"))).detail).toBe(
      `1,200${NBSP}files`,
    );
  });

  test("how far, by bytes: done files whole, the one downloading by its percent", () => {
    const summary = folderSummary([
      transfer("done", { size: 3_000_000 }),
      transfer("downloading", { size: 2_000_000, percent: 50, speed: 1_500 }),
      transfer("queued", { size: 5_000_000 }),
    ]);
    // 3 MB + 1 MB of 10 MB.
    expect(summary.percent).toBe(40);
    expect(summary.speed).toBe(1_500);
    expect(folderSummary([transfer("queued", { size: 0 })]).percent).toBe(0);
  });
});

describe("when a folder's downloads ended", () => {
  const at = (ended_at: string | null) => transfer("done", { ended_at });

  test("read as a time, not as text: slskd trims trailing zeros, so the fraction is 0 to 7 digits", () => {
    // As text ".5Z" sorts before "Z"; as a time it is half a second later.
    expect(endedAt([at("2026-12-15T10:00:13.5Z")])).toBe(Date.UTC(2026, 11, 15, 10, 0, 13, 500));
    expect(endedAt([at("2026-12-15T10:00:13Z")])).toBe(Date.UTC(2026, 11, 15, 10, 0, 13));
    expect(endedAt([at("2026-12-15T10:00:13.1234567Z")])).toBe(
      Date.UTC(2026, 11, 15, 10, 0, 13, 123),
    );
  });

  test("its latest file's, whatever their order; a file with no readable time does not count", () => {
    const early = at("2026-12-15T10:00:00Z");
    const late = at("2026-12-15T10:05:00Z");
    const latest = Date.UTC(2026, 11, 15, 10, 5);
    expect(endedAt([early, late, at(null)])).toBe(latest);
    expect(endedAt([late, at("soon"), early])).toBe(latest);
    // More files than a spread into `Math.max` can take.
    const many = Array.from({ length: 130_000 }, () => early);
    expect(endedAt([...many, late])).toBe(latest);
  });

  test("unknown when no file has a readable time", () => {
    expect(endedAt([at(null), at("soon")])).toBeNull();
    expect(endedAt([])).toBeNull();
  });
});

describe("the Downloads list, arranged", () => {
  type State = SoulseekTransfer["state"];

  /** A folder of one file per state, each ended at `minute` past ten. */
  function folder(path: string, minute: number | null, ...states: State[]): SoulseekTransferFolder {
    const ended_at =
      minute === null ? null : `2026-12-15T10:${String(minute).padStart(2, "0")}:00.1234567Z`;
    return {
      path,
      files: (states.length === 0 ? (["done"] as const) : states).map((state) =>
        transfer(state, { ended_at }),
      ),
    };
  }

  const by = (username: string, ...folders: SoulseekTransferFolder[]) => ({ username, folders });
  const NONE: ReadonlyMap<string, boolean> = new Map();

  /** What is on screen, as "person: folder folder". */
  function lines({ people }: ReturnType<typeof arrangeDownloads>): string[] {
    return people.map((p) => `${p.username}: ${p.folders.map((f) => f.path).join(" ")}`);
  }

  test("unfinished first, in slskd's order: people with one before people with none, and within a person", () => {
    const arranged = arrangeDownloads(
      [
        by("ann", folder("a1", 50)),
        by("bob", folder("b1", 1), folder("b2", null, "queued"), folder("b3", 2)),
        // Between two tries slskd words a file queued again and keeps the
        // failed try's time: the state decides, not the time.
        by("cat", folder("c1", 3), folder("c2", 59, "queued"), folder("c3", null, "downloading")),
      ],
      5,
      NONE,
    );
    expect(lines(arranged)).toEqual(["bob: b2 b3 b1", "cat: c2 c3 c1", "ann: a1"]);
    expect(arranged.left).toBe(0);
  });

  test("finished folders newest first, and people by their newest", () => {
    const arranged = arrangeDownloads(
      [by("ann", folder("a1", 1), folder("a2", 4)), by("bob", folder("b1", 2), folder("b2", 9), folder("b3", 5))],
      5,
      NONE,
    );
    expect(lines(arranged)).toEqual(["bob: b2 b3 b1", "ann: a2 a1"]);
  });

  test("an unknown time reads after every known one, and keeps slskd's order among its own", () => {
    const arranged = arrangeDownloads(
      [
        by("ann", folder("a1", null)),
        by("bob", folder("b1", null), folder("b2", 3), folder("b3", null), folder("b4", 7)),
        by("cat", folder("c1", null)),
        by("dan", folder("d1", 8)),
      ],
      10,
      NONE,
    );
    expect(lines(arranged)).toEqual(["dan: d1", "bob: b4 b2 b1 b3", "ann: a1", "cat: c1"]);
  });

  test("the cap keeps the newest across everyone, not the first on screen", () => {
    // Bob is first (one folder on its way), with five old finished folders;
    // Ann's have just finished. Counted down the screen, Bob's would take
    // every place and hers would vanish as they finished.
    const arranged = arrangeDownloads(
      [
        by("ann", folder("a1", 40), folder("a2", 41)),
        by("bob", ...[1, 2, 3, 4, 5].map((n) => folder(`b${n}`, n)), folder("b6", null, "queued")),
      ],
      5,
      NONE,
    );
    expect(lines(arranged)).toEqual(["bob: b6 b5 b4 b3", "ann: a2 a1"]);
    expect(arranged.left).toBe(2);
  });

  test("unfinished folders and folders with a failed file are always shown, and count for nothing", () => {
    const arranged = arrangeDownloads(
      [
        by("ann", folder("a1", 1), folder("a2", 2, "done", "failed"), folder("a3", 3, "failed")),
        // Cancelled is not a failure: an ordinary finished folder. (Usually the
        // owner's own act in slskd; slskd also cancels a file the other person
        // never queued, see BACKLOG.)
        by("bob", folder("b1", 4, "cancelled"), folder("b2", 5, "done", "cancelled"), folder("b3", 6)),
        by("cat", ...[1, 2, 3, 4, 5, 6].map((n) => folder(`c${n}`, null, "queued"))),
      ],
      2,
      NONE,
    );
    expect(lines(arranged)).toEqual(["cat: c1 c2 c3 c4 c5 c6", "bob: b3 b2", "ann: a3 a2"]);
    // b1 and a1.
    expect(arranged.left).toBe(2);
  });

  test("a person with no folder on screen is left out, but their folders are counted", () => {
    const arranged = arrangeDownloads(
      [by("old", folder("o1", 1), folder("o2", 2)), by("new", folder("n1", 9))],
      1,
      NONE,
    );
    expect(lines(arranged)).toEqual(["new: n1"]);
    expect(arranged.left).toBe(2);
  });

  test("a folder the owner opened stays past the cap, and the next press still adds five", () => {
    // Newest first f12 … f1; five fit, and f6 and f4, older, were opened.
    const people = [by("ann", ...Array.from({ length: 12 }, (_, i) => folder(`f${i + 1}`, i + 1)))];
    // Closed again counts too: the row does not go from under the press.
    const opened = new Map([
      [folderKey("ann", "f6"), true],
      [folderKey("ann", "f4"), false],
    ]);
    const before = arrangeDownloads(people, 5, opened);
    expect(lines(before)).toEqual(["ann: f12 f11 f10 f9 f8 f6 f4"]);
    expect(before.left).toBe(5);

    const after = arrangeDownloads(people, before.next, opened);
    expect(after.people[0]?.folders).toHaveLength(12);
    expect(after.left).toBe(0);

    // With more left than one press adds, exactly five.
    const first = arrangeDownloads(people, 2, opened);
    expect(first.left).toBe(8);
    expect(arrangeDownloads(people, first.next, opened).left).toBe(3);
  });

  test("a press that reveals fewer than five leaves places for the folders that finish next", () => {
    const finished = Array.from({ length: 7 }, (_, i) => folder(`f${i + 1}`, i + 1));
    const { left, next } = arrangeDownloads([by("ann", ...finished)], 5, NONE);
    expect(left).toBe(2);
    const later = arrangeDownloads([by("ann", ...finished, folder("f8", 8))], next, NONE);
    expect(lines(later)).toEqual(["ann: f8 f7 f6 f5 f4 f3 f2 f1"]);
    expect(later.left).toBe(0);
  });

  test("two people's folders of one path are two folders", () => {
    const people = [by("ann", folder("same", 1)), by("bob", folder("same", 2))];
    const arranged = arrangeDownloads(people, 0, new Map([[folderKey("ann", "same"), true]]));
    expect(lines(arranged)).toEqual(["ann: same"]);
    expect(arranged.left).toBe(1);
  });
});
