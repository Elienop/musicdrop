import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { expect, test, vi } from "vitest";

import {
  type ActivityItem,
  activityPollMs,
  useReadLonger,
  useRunItems,
} from "@/api/useActivityHistory";
import { server } from "@/test/msw-server";

const RUNS_URL = `${window.location.origin}/api/activity/runs`;
const ITEMS_URL = `${window.location.origin}/api/activity/runs/:runId/items`;

function wrapper({ children }: Readonly<{ children: ReactNode }>) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function item(id: number): ActivityItem {
  return {
    id,
    at: "2027-01-01T14:02:00Z",
    kind: "album",
    label: `Album ${id}`,
    result: "ok",
    status: "imported",
    detail: null,
    hits: 1,
    last_at: null,
    album_id: null,
    item_id: null,
  };
}

/** Serves `total` items and keeps the page sizes it was asked for. */
function serve(total: number) {
  const asked: string[] = [];
  server.use(
    http.get(ITEMS_URL, ({ request }) => {
      const query = new URL(request.url).searchParams;
      const offset = Number(query.get("offset"));
      const limit = Number(query.get("limit"));
      asked.push(`${offset}+${limit}`);
      if (limit > 200) return HttpResponse.json({ detail: [] }, { status: 422 });
      const ids = Array.from({ length: total }, (_, i) => i + 1);
      return HttpResponse.json({
        total,
        items: ids.slice(offset, offset + limit).map(item),
      });
    }),
  );
  return asked;
}

function renderItems(limit: number) {
  return renderHook(
    () =>
      useRunItems(7, { result: "ok", limit, enabled: true, running: false }),
    { wrapper },
  );
}

test("past the server's 200 a request, a longer list is read in pieces", async () => {
  const asked = serve(1_000);
  const { result } = renderItems(250);
  await waitFor(() => expect(result.current.data).toBeDefined());
  expect(asked).toEqual(["0+200", "200+50"]);
  expect(result.current.data?.total).toBe(1_000);
  expect(result.current.data?.rows.map((row) => row.id)).toEqual(
    Array.from({ length: 250 }, (_, i) => i + 1),
  );
});

test("pieces that answer out of order are still joined in order", async () => {
  const answered: number[] = [];
  server.use(
    http.get(ITEMS_URL, async ({ request }) => {
      const query = new URL(request.url).searchParams;
      const offset = Number(query.get("offset"));
      // Each piece waits for the one after it, so they answer last to first.
      if (offset > 0 && offset < 600) {
        await vi.waitFor(() => expect(answered).toContain(offset + 200));
      }
      answered.push(offset);
      const size = Number(query.get("limit"));
      return HttpResponse.json({
        total: 1_000,
        items: Array.from({ length: size }, (_, i) => item(offset + i + 1)),
      });
    }),
  );
  const { result } = renderItems(650);
  await waitFor(() => expect(result.current.data).toBeDefined());
  expect(answered).toEqual([0, 600, 400, 200]);
  expect(result.current.data?.rows.map((row) => row.id)).toEqual(
    Array.from({ length: 650 }, (_, i) => i + 1),
  );
});

test("one piece that fails fails the whole read", async () => {
  serve(1_000);
  server.use(
    http.get(ITEMS_URL, ({ request }) =>
      new URL(request.url).searchParams.get("offset") === "400"
        ? new HttpResponse(null, { status: 500 })
        : undefined,
    ),
  );
  const { result } = renderItems(650);
  await waitFor(() => expect(result.current.isError).toBe(true));
  expect(result.current.data).toBeUndefined();
});

test("a huge count from the address bar asks for no more than there is", async () => {
  const asked = serve(3);
  const { result } = renderItems(1_000_000_000);
  await waitFor(() => expect(result.current.data?.rows).toHaveLength(3));
  expect(asked).toEqual(["0+200"]);
});

test.each<
  [string, (read: ReturnType<typeof useReadLonger>) => Promise<{ total: number }>]
>([
  ["jobs", (read) => read.runs({ limit: 60, problemsOnly: false })],
  ["a job's lines", (read) => read.items(7, { result: "ok", limit: 100, running: true })],
])("a longer list of %s is read from the server however fresh the last one", async (_, read) => {
  let total = 0;
  server.use(
    http.get(RUNS_URL, () => HttpResponse.json({ total: ++total, runs: [] })),
    http.get(ITEMS_URL, () => HttpResponse.json({ total: ++total, items: [] })),
  );
  const { result } = renderHook(() => useReadLonger(), { wrapper });
  expect((await read(result.current)).total).toBe(1);
  expect((await read(result.current)).total).toBe(2);
});

test.each([
  ["a running job", ["done", "running"], 3_000],
  ["only finished jobs", ["done", "failed"], 30_000],
  ["an empty list", [], 30_000],
])("%s is asked about again every so often", (_, outcomes, ms) => {
  expect(activityPollMs(outcomes.map((outcome) => ({ outcome })))).toBe(ms);
});
