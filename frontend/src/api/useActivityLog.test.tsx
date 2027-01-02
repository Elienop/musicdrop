import { focusManager, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";

import { createAppQueryClient } from "@/api/queryClient";
import { useActivityLog } from "@/api/useActivityLog";
import { logLine, logLines, serveLog } from "@/test/activityLog";

/** Reads the log with the app's own client, which calls a read fresh for 30 s. */
function renderLog(problemsOnly = false, client = createAppQueryClient()) {
  return renderHook(useActivityLog, {
    initialProps: { problemsOnly },
    wrapper: ({ children }: Readonly<{ children: ReactNode }>) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

type Log = ReturnType<typeof renderLog>["result"];

const texts = (log: Log) =>
  log.current.data?.pages.flatMap((page) => page.lines.map((line) => line.text));

afterEach(() => {
  vi.useRealTimers();
  focusManager.setFocused(undefined);
});

test("the first page names no place and no size, each next one the line before it", async () => {
  const lines = logLines(120);
  const asked = serveLog(lines);
  const { result } = renderLog();
  await waitFor(() => expect(result.current.data?.pages).toHaveLength(1));
  await act(() => result.current.fetchNextPage());
  await act(() => result.current.fetchNextPage());
  expect(asked.map((search) => Object.fromEntries(new URLSearchParams(search)))).toEqual([
    { problems_only: "false" },
    { problems_only: "false", before: lines[49]?.id },
    { problems_only: "false", before: lines[99]?.id },
  ]);
  await waitFor(() => expect(texts(result)).toEqual(lines.map((line) => line.text)));
  expect(result.current.hasNextPage).toBe(false);
});

test("a refresh reads every page again, each from where the new one before it ends", async () => {
  const lines = logLines(80);
  const asked = serveLog(lines);
  const { result } = renderLog();
  await waitFor(() => expect(result.current.data?.pages).toHaveLength(1));
  await act(() => result.current.fetchNextPage());
  lines.unshift(logLine(81));
  await act(() => result.current.refetch());
  await waitFor(() => expect(texts(result)).toEqual(lines.map((line) => line.text)));
  expect(asked).toHaveLength(4);
  expect(new URLSearchParams(asked[3]).get("before")).toBe(lines[49]?.id);
});

test("problems only is asked of the server", async () => {
  const asked = serveLog([logLine(2), logLine(1, { level: "ERROR" })]);
  const { result } = renderLog(true);
  await waitFor(() => expect(texts(result)).toEqual(["Line 1"]));
  expect(asked).toEqual(["?problems_only=true"]);
});

test("opening the view again reads it again, however fresh the last read", async () => {
  const lines = logLines(1);
  const asked = serveLog(lines);
  const client = createAppQueryClient();
  const first = renderLog(false, client);
  await waitFor(() => expect(texts(first.result)).toEqual(["Line 1"]));
  first.unmount();
  lines.unshift(logLine(2));
  const second = renderLog(false, client);
  await waitFor(() => expect(texts(second.result)).toEqual(["Line 2", "Line 1"]));
  expect(asked).toHaveLength(2);
});

test("so does going back to all lines after Problems only", async () => {
  const lines = logLines(1);
  const asked = serveLog(lines);
  const { result, rerender } = renderLog();
  await waitFor(() => expect(texts(result)).toEqual(["Line 1"]));
  rerender({ problemsOnly: true });
  await waitFor(() => expect(texts(result)).toEqual([]));
  lines.unshift(logLine(2));
  rerender({ problemsOnly: false });
  await waitFor(() => expect(texts(result)).toEqual(["Line 2", "Line 1"]));
  expect(asked).toHaveLength(3);
});

test("two minutes on screen ask for nothing more", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const asked = serveLog(logLines(1));
  const { result } = renderLog();
  await waitFor(() => expect(texts(result)).toEqual(["Line 1"]));
  await act(() => vi.advanceTimersByTimeAsync(120_000));
  expect(asked).toHaveLength(1);
});

test.each<[string, () => void]>([
  [
    "the connection",
    () => {
      window.dispatchEvent(new Event("offline"));
      window.dispatchEvent(new Event("online"));
    },
  ],
  [
    "the window's focus",
    () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    },
  ],
])("%s coming back asks for nothing more", async (_, comeBack) => {
  const asked = serveLog(logLines(1));
  const { result } = renderLog();
  await waitFor(() => expect(texts(result)).toEqual(["Line 1"]));
  act(comeBack);
  // A read would start at once; this is time for its request to arrive.
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  expect(asked).toHaveLength(1);
});
