import { describe, expect, test } from "vitest";

import type { SoulseekFile, SoulseekPerson } from "@/api/useSoulseek";
import {
  arrangePeople,
  fileFacts,
  fileKey,
  folderTick,
  formatAttributes,
  newFileCount,
  personFacts,
  queuedLine,
  sortFiles,
  tickedFiles,
  withRead,
} from "@/pages/find/soulseekFiles";

function file(overrides: Partial<SoulseekFile> = {}): SoulseekFile {
  return {
    name: "01 Petit Papa Noël.flac",
    size: 8_600_000,
    length: 187,
    bit_rate: null,
    bit_depth: null,
    sample_rate: null,
    is_variable_bit_rate: null,
    ...overrides,
  };
}

function person(username: string, overrides: Partial<SoulseekPerson> = {}): SoulseekPerson {
  return {
    username,
    upload_speed: 1_000_000,
    free_slot: true,
    queue_length: 0,
    folders: [],
    ...overrides,
  };
}

describe("formatAttributes reads as slskd's page", () => {
  test.each([
    ["lossless", file({ bit_depth: 16, sample_rate: 44_100 }), "16/44.1kHz"],
    ["lossless at a round rate", file({ bit_depth: 24, sample_rate: 48_000 }), "24/48kHz"],
    // A lossless file's bit rate is ignored, as slskd ignores it.
    ["lossless with a bit rate", file({ bit_depth: 16, sample_rate: 44_100, bit_rate: 1411 }), "16/44.1kHz"],
    ["lossy", file({ bit_rate: 320 }), "320 kbps"],
    ["lossy, constant", file({ bit_rate: 320, is_variable_bit_rate: false }), "320 kbps"],
    ["lossy, variable", file({ bit_rate: 245, is_variable_bit_rate: true }), "245 kbps, VBR"],
    // Half of a lossless pair is not lossless: slskd needs both.
    ["a depth with no rate", file({ bit_depth: 16, bit_rate: 900 }), "900 kbps"],
    ["nothing sent", file(), ""],
    ["VBR with no rate", file({ is_variable_bit_rate: true }), ""],
  ])("%s", (_case, given, expected) => {
    expect(formatAttributes(given)).toBe(expected);
  });
});

describe("arrangePeople", () => {
  const slow = person("slow", { upload_speed: 100, queue_length: 0 });
  const fast = person("fast", { upload_speed: 900, queue_length: 7 });
  const busy = person("busy", { upload_speed: 5_000, queue_length: 3, free_slot: false });
  const mid = person("mid", { upload_speed: 500, queue_length: 0 });

  test("speed: fastest first", () => {
    expect(arrangePeople([slow, fast, busy, mid], "speed", false).map((p) => p.username)).toEqual(
      ["busy", "fast", "mid", "slow"],
    );
  });

  test("queue: shortest first, ties in slskd's order", () => {
    expect(arrangePeople([slow, fast, busy, mid], "queue", false).map((p) => p.username)).toEqual(
      ["slow", "mid", "busy", "fast"],
    );
  });

  test("hiding drops people with no free slot, and leaves the input alone", () => {
    const people = [slow, busy, fast];
    expect(arrangePeople(people, "speed", true).map((p) => p.username)).toEqual(["fast", "slow"]);
    expect(people.map((p) => p.username)).toEqual(["slow", "busy", "fast"]);
  });
});

test("files sort by name with numbers read as numbers", () => {
  const names = sortFiles([file({ name: "10 b.flac" }), file({ name: "2 a.flac" }), file({ name: "1 c.flac" })]).map(
    (f) => f.name,
  );
  expect(names).toEqual(["1 c.flac", "2 a.flac", "10 b.flac"]);
});

test("a file's key is slskd's filename: folder and name at a backslash", () => {
  expect(fileKey(String.raw`music\Xmas`, "a.mp3")).toBe(String.raw`music\Xmas\a.mp3`);
  expect(fileKey("", "a.mp3")).toBe("a.mp3");
});

test("only listed files count as ticked", () => {
  const folders = [
    { path: "A", files: [file({ name: "1.flac", size: 10 }), file({ name: "2.flac", size: 20 })] },
    { path: "B", files: [file({ name: "1.flac", size: 30 })] },
  ];
  // "A\3.flac" was ticked once and is no longer listed.
  const ticked = new Set([fileKey("A", "2.flac"), fileKey("A", "3.flac"), fileKey("B", "1.flac")]);
  expect(tickedFiles(folders, ticked)).toEqual([
    { folder: "A", name: "2.flac", size: 20 },
    { folder: "B", name: "1.flac", size: 30 },
  ]);
});

test("ticked files are sent in the table's order, by name, not the peer's", () => {
  const folders = [
    {
      path: "A",
      files: [file({ name: "10 c.flac" }), file({ name: "2 b.flac" }), file({ name: "1 a.flac" })],
    },
  ];
  const ticked = new Set(folders[0]?.files.map((listed) => fileKey("A", listed.name)));
  expect(tickedFiles(folders, ticked).map((listed) => listed.name)).toEqual([
    "1 a.flac",
    "2 b.flac",
    "10 c.flac",
  ]);
});

test("a folder's box: all, some or none", () => {
  const keys = ["a", "b"];
  expect(folderTick(keys, new Set())).toBe(false);
  expect(folderTick(keys, new Set(["a", "elsewhere"]))).toBe("indeterminate");
  expect(folderTick(keys, new Set(["a", "b"]))).toBe(true);
});

test("the queued line never says failed", () => {
  expect(queuedLine({ queued: 12, failed: 0 })).toBe("12 queued.");
  expect(queuedLine({ queued: 10, failed: 2 })).toBe("10 queued, 2 not queued.");
});

test("a person's line and a file's narrow-screen line", () => {
  expect(personFacts(person("x", { upload_speed: 17_370_000, free_slot: false, queue_length: 4 }))).toBe(
    "Upload\u00a0speed\u00a017.4\u00a0MB/s \u00b7\u00a0Free\u00a0slot:\u00a0no \u00b7\u00a0Queue\u00a04",
  );
  expect(fileFacts(file({ size: 7_890_000, bit_rate: 320, length: 205 }))).toBe(
    "7.9 MB · 320 kbps · 3:25",
  );
  // Missing parts leave no empty segment.
  expect(fileFacts(file({ size: 999, length: null }))).toBe("999 B");
});

describe("a folder read over the search's listing", () => {
  const listed = {
    path: "A",
    files: [
      file({ name: "1.mp3", size: 10, bit_rate: 245, is_variable_bit_rate: true, length: 205 }),
      file({ name: "2.flac", size: 20, bit_depth: 16, sample_rate: 44_100, length: 187 }),
    ],
  };

  test("a listed file the reply gives no details for keeps the search's; the reply's size stands", () => {
    const read = { path: "A", files: [file({ name: "1.mp3", size: 11, length: null })] };
    expect(withRead(listed, read)).toEqual({
      path: "A",
      files: [file({ name: "1.mp3", size: 11, bit_rate: 245, is_variable_bit_rate: true, length: 205 })],
    });
  });

  test("details the reply gives win, attributes and length each on their own", () => {
    const read = {
      path: "A",
      files: [
        // No VBR flag: the search's VBR belongs to its own bit rate, not this one.
        file({ name: "1.mp3", bit_rate: 320, length: null }),
        file({ name: "2.flac", length: 190 }),
      ],
    };
    expect(withRead(listed, read).files).toEqual([
      file({ name: "1.mp3", bit_rate: 320, length: 205 }),
      file({ name: "2.flac", bit_depth: 16, sample_rate: 44_100, length: 190 }),
    ]);
  });

  test("a file only the read found is as the reply gave it", () => {
    const found = file({ name: "3.mp3", length: null });
    expect(withRead(listed, { path: "A", files: [found] }).files).toEqual([found]);
  });

  test("how many files the read found that the search had not listed", () => {
    const same = { path: "A", files: [file({ name: "2.flac" }), file({ name: "1.mp3" })] };
    expect(newFileCount(listed, same)).toBe(0);
    // Fewer files is still nothing new.
    expect(newFileCount(listed, { path: "A", files: [file({ name: "1.mp3" })] })).toBe(0);
    expect(newFileCount(listed, { path: "A", files: [...same.files, file({ name: "3.mp3" })] })).toBe(
      1,
    );
  });

  test("judged by name, not by count: as many files as listed can still hold a new one", () => {
    const swapped = { path: "A", files: [file({ name: "1.mp3" }), file({ name: "3.mp3" })] };
    expect(swapped.files).toHaveLength(listed.files.length);
    expect(newFileCount(listed, swapped)).toBe(1);
  });
});
