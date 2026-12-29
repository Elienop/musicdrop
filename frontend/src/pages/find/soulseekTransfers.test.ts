import { describe, expect, test } from "vitest";

import type { SoulseekTransfer } from "@/api/useSoulseek";
import { SEGMENT_SEP as SEP } from "@/lib/format";
import {
  fileLine,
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
