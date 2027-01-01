import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { expect, test } from "vitest";

import {
  type ActivityItem,
  activityPollMs,
  useRunItems,
} from "@/api/useActivityHistory";
import { server } from "@/test/msw-server";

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

test("a huge count from the address bar asks for no more than there is", async () => {
  const asked = serve(3);
  const { result } = renderItems(1_000_000_000);
  await waitFor(() => expect(result.current.data?.rows).toHaveLength(3));
  expect(asked).toEqual(["0+200"]);
});

test.each([
  ["a running job", ["done", "running"], 3_000],
  ["only finished jobs", ["done", "failed"], 30_000],
  ["an empty list", [], 30_000],
])("%s is asked about again every so often", (_, outcomes, ms) => {
  expect(activityPollMs(outcomes.map((outcome) => ({ outcome })))).toBe(ms);
});
