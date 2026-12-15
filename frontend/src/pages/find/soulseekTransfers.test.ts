import { describe, expect, test } from "vitest";

import type { SoulseekTransfer } from "@/api/useSoulseek";
import { SEGMENT_SEP as SEP } from "@/lib/format";
import {
  fileLine,
  folderName,
  folderSummary,
  formatSpeed,
} from "@/pages/find/soulseekTransfers";

function transfer(
  state: SoulseekTransfer["state"],
  overrides: Partial<SoulseekTransfer> = {},
): SoulseekTransfer {
  return { id: "x", name: "01.mp3", size: 1_000_000, state, percent: 0, speed: 0, ...overrides };
}

test("a folder is named by the last part of the peer's path", () => {
  expect(folderName(String.raw`share\Artist\Album`)).toBe("Album");
  expect(folderName("share\\Artist\\Album\\")).toBe("Album");
  expect(folderName("Album")).toBe("Album");
  expect(folderName("")).toBe("No folder");
});

test("a speed is bytes per second through the app's formatter", () => {
  expect(formatSpeed(1_234_567.8)).toBe("1.2 MB/s");
  expect(formatSpeed(512.4)).toBe("512 B/s");
  expect(formatSpeed(-1)).toBe("0 B/s");
});

test("a file's line: its state, and while downloading its percent and speed", () => {
  expect(fileLine(transfer("queued"))).toBe("Queued");
  expect(fileLine(transfer("done", { percent: 100 }))).toBe("Done");
  expect(fileLine(transfer("downloading", { percent: 42.6, speed: 2_000_000 }))).toBe(
    `Downloading${SEP}43%${SEP}2.0 MB/s`,
  );
  // Out-of-range percents are held to 0..100.
  expect(fileLine(transfer("downloading", { percent: 140 }))).toBe(
    `Downloading${SEP}100%${SEP}0 B/s`,
  );
});

describe("a folder in one line", () => {
  test.each([
    ["every file done", [transfer("done"), transfer("done")], "done", "2 files"],
    ["one file queued", [transfer("queued")], "queued", "1 file"],
    [
      "a peer sends one at a time",
      [transfer("downloading"), transfer("queued"), transfer("done")],
      "downloading",
      `1 of 3 done`,
    ],
    ["queued after some done", [transfer("done"), transfer("queued")], "queued", "1 of 2 done"],
    [
      "finished, some failed",
      [transfer("done"), transfer("failed"), transfer("cancelled")],
      "failed",
      `1 of 3 done${SEP}1 failed${SEP}1 cancelled`,
    ],
    ["every file failed", [transfer("failed"), transfer("failed")], "failed", "2 files"],
    [
      "finished, some cancelled",
      [transfer("done"), transfer("cancelled")],
      "cancelled",
      `1 of 2 done${SEP}1 cancelled`,
    ],
  ] as const)("%s", (_, files, state, detail) => {
    const summary = folderSummary(files);
    expect(summary.state).toBe(state);
    expect(summary.detail).toBe(detail);
  });

  test("a count past a thousand reads with a separator", () => {
    expect(folderSummary(Array.from({ length: 1200 }, () => transfer("done"))).detail).toBe(
      "1,200 files",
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
