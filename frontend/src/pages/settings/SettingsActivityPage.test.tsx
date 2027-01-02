import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, test, vi } from "vitest";

import { createAppQueryClient } from "@/api/queryClient";
import type {
  ActivityItem,
  ActivityRun,
  ActivitySummary,
} from "@/api/useActivityHistory";
import { SEGMENT_SEP } from "@/lib/format";
import { SettingsActivityPage } from "@/pages/settings/SettingsActivityPage";
import { clockTime } from "@/pages/settings/activity/activityTime";
import { logLine, serveLog } from "@/test/activityLog";
import { server } from "@/test/msw-server";

const SUMMARY_URL = `${window.location.origin}/api/activity/summary`;
const RUNS_URL = `${window.location.origin}/api/activity/runs`;
const ITEMS_URL = `${window.location.origin}/api/activity/runs/:runId/items`;

const quiet: ActivitySummary = {
  available: true,
  failed_24h: 0,
  connection_problems_24h: 0,
  waiting_for_review: 0,
};

/** Today at 14:02 by this browser's clock, `offset` seconds on. */
function today(offset = 0): string {
  const at = new Date();
  at.setHours(14, 2, offset, 0);
  return at.toISOString();
}

/** 14:02 as the page prints it, with the plain spaces `toHaveTextContent`
 * compares by (some locales put a narrow one before "PM"). */
const CLOCK = clockTime(today()).replaceAll(/\s/g, " ");

let nextId = 1;

function makeItem(over: Partial<ActivityItem> = {}): ActivityItem {
  return {
    id: nextId++,
    at: today(),
    kind: "album",
    label: "Kamelot · Epica",
    result: "ok",
    status: "imported",
    detail: null,
    hits: 1,
    last_at: null,
    album_id: null,
    item_id: null,
    ...over,
  };
}

function makeRun(over: Partial<ActivityRun> = {}): ActivityRun {
  const problems = over.problems ?? [];
  return {
    id: nextId++,
    kind: "import",
    trigger: "manual",
    subject: "New music",
    started_at: today(),
    finished_at: today(192),
    outcome: "done",
    error: null,
    counts: {},
    unlisted: 0,
    problem_total: problems.length,
    ...over,
    problems,
  };
}

/** A word this version's types do not know, as a newer server can send. */
function newer<T extends object>(row: T, over: Record<string, string>): T {
  return Object.assign(row, over);
}

/** Serves the three endpoints and keeps each query it was asked. */
function serve({
  summary = quiet,
  runs = [],
  items = () => [],
}: {
  summary?: ActivitySummary;
  runs?: ActivityRun[];
  items?: (result: string) => ActivityItem[];
}) {
  const asked = { runs: [] as string[], items: [] as string[] };
  const page = <T,>(rows: T[], query: URLSearchParams) => {
    const offset = Number(query.get("offset"));
    return rows.slice(offset, offset + Number(query.get("limit")));
  };
  server.use(
    http.get(SUMMARY_URL, () => HttpResponse.json(summary)),
    http.get(RUNS_URL, ({ request }) => {
      const query = new URL(request.url).searchParams;
      asked.runs.push(
        `${query.get("offset")}+${query.get("limit")} problems=${query.get("problems_only")}`,
      );
      return HttpResponse.json({ total: runs.length, runs: page(runs, query) });
    }),
    http.get(ITEMS_URL, ({ request, params }) => {
      const query = new URL(request.url).searchParams;
      const result = query.get("result") ?? "";
      asked.items.push(
        `${String(params.runId)} ${result} ${query.get("offset")}+${query.get("limit")}`,
      );
      const rows = items(result);
      return HttpResponse.json({ total: rows.length, items: page(rows, query) });
    }),
  );
  return asked;
}

function renderPage(
  entry = "/settings/activity",
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  const router = createMemoryRouter(
    [
      { path: "/settings/activity", element: <SettingsActivityPage /> },
      { path: "/elsewhere", element: <p>elsewhere</p> },
      { path: "/review", element: <p>review page</p> },
    ],
    { initialEntries: ["/elsewhere", entry], initialIndex: 1 },
  );
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

/** The list entry of one job, found by its heading. */
async function findRun(heading: string | RegExp): Promise<HTMLElement> {
  // The separator's second space does not break, and a name keeps it as it is.
  const name =
    typeof heading === "string"
      ? heading.replaceAll(" · ", SEGMENT_SEP)
      : heading;
  const title = await screen.findByRole("heading", { level: 3, name });
  return title.closest("li")!;
}

describe("the jobs", () => {
  test("shows problems open and folds successes into one line", async () => {
    serve({
      runs: [
        makeRun({
          counts: {
            already_imported: 4012,
            connection_failed: 1,
            failed: 1,
            imported: 12,
            sent_to_review: 1,
          },
          problems: [
            makeItem({
              kind: "connection",
              label: "MusicBrainz",
              result: "failed",
              status: "connection_failed",
              detail: "HTTP 503",
              hits: 2,
            }),
            makeItem({
              label: "Savatage · Edge of Thorns",
              result: "failed",
              status: "replace_refused",
              detail: "The old copy is still in use",
            }),
            makeItem({ result: "attention", status: "sent_to_review" }),
          ],
        }),
      ],
    });
    renderPage();

    const run = await findRun("Import · New music");
    const problems = within(run).getAllByRole("listitem");
    expect(problems).toHaveLength(3);
    expect(problems[0]).toHaveTextContent(
      `MusicBrainz request failed · HTTP 503 · 2 times${CLOCK}`,
    );
    expect(problems[1]).toHaveTextContent(
      "Savatage · Edge of ThornsNot replacedThe old copy is still in use",
    );
    expect(problems[2]).toHaveTextContent("Kamelot · EpicaSent to review");
    // The full count, the local time and how long it took.
    expect(run).toHaveTextContent(
      `3 problems · Today ${CLOCK} · 3m 12s`,
    );
    // Only what is not already open above it.
    expect(
      within(run).getByText(/albums imported/),
    ).toHaveTextContent(/^12 albums imported · 4,012 already imported$/);
    expect(
      within(run).getByRole("button", { name: "Show 12 imported albums" }),
    ).toHaveAttribute("aria-expanded", "false");
  });

  test("opens the folded line to fifty items and Show more asks for the next fifty", async () => {
    const albums = Array.from({ length: 120 }, (_, i) =>
      makeItem({ label: `Album ${i + 1}`, detail: "9 tracks · 97% match" }),
    );
    const run = makeRun({ id: 7, counts: { imported: 120 } });
    const asked = serve({ runs: [run], items: () => albums });
    const user = userEvent.setup();
    renderPage();

    const section = await findRun(/^Import/);
    expect(asked.items).toEqual([]); // nothing is read until it is opened
    await user.click(
      within(section).getByRole("button", { name: "Show 120 imported albums" }),
    );
    expect(await within(section).findByText("Album 50")).toBeInTheDocument();
    expect(within(section).queryByText("Album 51")).not.toBeInTheDocument();
    expect(within(section).getAllByRole("listitem")[0]).toHaveTextContent(
      "Album 1Imported · 9 tracks · 97% match",
    );

    await user.click(
      within(section).getByRole("button", { name: "Show more albums (70 left)" }),
    );
    expect(await within(section).findByText("Album 100")).toBeInTheDocument();
    expect(asked.items).toEqual(["7 ok 0+50", "7 ok 0+100"]);
    // Focus goes on to the first new line, so Tab does not start over.
    expect(within(section).getByText("Album 51").closest("li")).toHaveFocus();

    await user.click(
      within(section).getByRole("button", { name: "Hide 120 imported albums" }),
    );
    expect(within(section).queryByText("Album 1")).not.toBeInTheDocument();
  });

  test("a job shows its first ten problems, and each Show more adds twenty", async () => {
    const problems = Array.from({ length: 75 }, (_, i) =>
      makeItem({
        label: `Problem ${i + 1}`,
        result: "attention",
        status: "sent_to_review",
      }),
    );
    const asked = serve({
      runs: [
        makeRun({
          id: 9,
          counts: { sent_to_review: 75 },
          problems: problems.slice(0, 50),
          problem_total: 75,
        }),
      ],
      items: () => problems,
    });
    const user = userEvent.setup();
    renderPage();

    const section = await findRun(/^Import/);
    expect(section).toHaveTextContent("75 problems");
    const shown = () =>
      within(section)
        .getAllByRole("listitem")
        .map((row) => row.querySelector("bdi")?.textContent);
    const first = (count: number) =>
      problems.slice(0, count).map((item) => item.label);
    expect(shown()).toEqual(first(10));
    expect(asked.items).toEqual([]);

    // Past the fifty that came with the job, and to the end.
    for (const [left, rows, focused] of [
      [65, 30, 11],
      [45, 50, 31],
      [25, 70, 51],
      [5, 75, 71],
    ]) {
      await user.click(
        within(section).getByRole("button", {
          name: `Show more problems (${left} left)`,
        }),
      );
      expect(
        await within(section).findByText(`Problem ${rows}`),
      ).toBeInTheDocument();
      expect(shown()).toEqual(first(rows));
      expect(
        within(section).getByText(`Problem ${focused}`).closest("li"),
      ).toHaveFocus();
    }
    expect(
      within(section).queryByRole("button", { name: /Show more/ }),
    ).not.toBeInTheDocument();
    // One read per press, and none for the list the page then shows.
    expect(asked.items).toEqual([
      "9 problem 0+30",
      "9 problem 0+50",
      "9 problem 0+70",
      "9 problem 0+90",
    ]);
  });

  test("ten problems are all shown, with no button", async () => {
    const problems = Array.from({ length: 10 }, () =>
      makeItem({ result: "failed", status: "failed" }),
    );
    serve({ runs: [makeRun({ problems })] });
    renderPage();
    const section = await findRun(/^Import/);
    expect(within(section).getAllByRole("listitem")).toHaveLength(10);
    expect(
      within(section).queryByRole("button", { name: /Show more/ }),
    ).not.toBeInTheDocument();
  });

  test("an unknown status first seen on the eleventh problem stays off the successes line", async () => {
    const problems = Array.from({ length: 11 }, (_, i) =>
      makeItem({
        label: `Problem ${i + 1}`,
        result: "failed",
        status: i < 10 ? "failed" : "never_answered",
      }),
    );
    serve({
      runs: [
        makeRun({
          counts: { imported: 3, failed: 10, never_answered: 1 },
          problems,
        }),
      ],
    });
    renderPage();
    const section = await findRun(/^Import/);
    expect(within(section).queryByText("Problem 11")).not.toBeInTheDocument();
    expect(within(section).getByText(/albums imported/)).toHaveTextContent(
      /^3 albums imported$/,
    );
  });

  test("problems that cannot be read leave the first ten and the button", async () => {
    const problems = Array.from({ length: 50 }, (_, i) =>
      makeItem({ label: `Problem ${i + 1}`, result: "failed", status: "failed" }),
    );
    serve({ runs: [makeRun({ problems, problem_total: 60 })] });
    server.use(http.get(ITEMS_URL, () => new HttpResponse(null, { status: 500 })));
    const user = userEvent.setup();
    renderPage();

    const section = await findRun(/^Import/);
    await user.click(
      within(section).getByRole("button", { name: "Show more problems (50 left)" }),
    );
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Couldn’t load more.",
    );
    expect(within(section).getAllByRole("listitem")).toHaveLength(10);
    const more = within(section).getByRole("button", {
      name: "Show more problems (50 left)",
    });
    expect(more).toHaveFocus();
    // At the left edge, so the message beside it moves nothing.
    expect(more.parentElement).toHaveClass("flex-wrap");
    expect(more.parentElement).not.toHaveClass("flex-col");
  });

  test("a failed Show more keeps the opened successes, and another press adds the rest", async () => {
    const albums = Array.from({ length: 60 }, (_, i) =>
      makeItem({ label: `Album ${i + 1}` }),
    );
    serve({
      runs: [makeRun({ id: 7, counts: { imported: 60 } })],
      items: () => albums,
    });
    const user = userEvent.setup();
    renderPage();
    const section = await findRun(/^Import/);
    await user.click(
      within(section).getByRole("button", { name: "Show 60 imported albums" }),
    );
    const more = await within(section).findByRole("button", {
      name: "Show more albums (10 left)",
    });
    server.use(
      http.get(ITEMS_URL, () => new HttpResponse(null, { status: 500 }), {
        once: true,
      }),
    );
    await user.click(more);
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Couldn’t load more.",
    );
    expect(within(section).getByText("Album 50")).toBeInTheDocument();
    expect(more).toBeInTheDocument();
    expect(more).toHaveFocus();

    await user.click(more);
    expect(await within(section).findByText("Album 60")).toBeInTheDocument();
    expect(within(section).queryByRole("alert")).not.toBeInTheDocument();
    expect(within(section).getByText("Album 51").closest("li")).toHaveFocus();
  });

  test("successes that cannot be read at all offer a retry", async () => {
    serve({
      runs: [makeRun({ counts: { imported: 1 } })],
      items: () => [makeItem({ label: "Album 1" })],
    });
    server.use(
      http.get(ITEMS_URL, () => new HttpResponse(null, { status: 500 }), {
        once: true,
      }),
    );
    const user = userEvent.setup();
    renderPage();
    const section = await findRun(/^Import/);
    await user.click(
      within(section).getByRole("button", { name: "Show 1 imported album" }),
    );
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Couldn’t load the list.",
    );
    await user.click(within(section).getByRole("button", { name: "Retry" }));
    expect(await within(section).findByText("Album 1")).toBeInTheDocument();
  });

  test("a job that only counted has nothing to open", async () => {
    serve({
      runs: [
        makeRun({
          kind: "disk_sync",
          subject: "Whole library",
          counts: { unchanged: 4012 },
        }),
      ],
    });
    renderPage();
    const run = await findRun("Disk sync · Whole library");
    expect(within(run).getByText("4,012 unchanged")).toBeInTheDocument();
    expect(within(run).queryByRole("button")).not.toBeInTheDocument();
  });

  test("a failed job shows its error under the header", async () => {
    serve({
      runs: [
        makeRun({
          outcome: "failed",
          error: "The library folder is not there",
          finished_at: today(1),
        }),
      ],
    });
    renderPage();
    const run = await findRun(/^Import/);
    expect(run).toHaveTextContent(
      `Import · New musicFailed · Today ${CLOCK} · 1sThe library folder is not there`,
    );
  });

  test.each([
    ["done", "", true],
    ["stopped", "", true],
    ["running", "", false],
    // Its header says "Failed": that is a report.
    ["failed", "", false],
    // Cut off by a restart: it may have left work half done without a line.
    ["interrupted", "", false],
    ["interrupted", "?problems=1", false],
  ])("an empty %s job%s says Nothing to report: %s", async (outcome, view, says) => {
    serve({
      runs: [
        makeRun({
          outcome,
          finished_at: outcome === "running" ? null : today(3),
        }),
      ],
    });
    renderPage(`/settings/activity${view}`);
    const run = await findRun(/^Import/);
    expect(within(run).queryAllByText("Nothing to report")).toHaveLength(
      says ? 1 : 0,
    );
    // Its header only, or the header and that line.
    expect(run.children).toHaveLength(says ? 2 : 1);
  });

  test("the start time never breaks inside itself", async () => {
    serve({ runs: [makeRun()] });
    renderPage();
    const run = await findRun(/^Import/);
    // jsdom has no layout, so this pins the class.
    expect(within(run).getByText(/^Today/)).toHaveClass("whitespace-nowrap");
  });

  test("a job that lists none of what it counted says so", async () => {
    serve({ runs: [makeRun({ counts: { imported: 1 } })] });
    const user = userEvent.setup();
    renderPage();
    const run = await findRun(/^Import/);
    await user.click(
      within(run).getByRole("button", { name: "Show 1 imported album" }),
    );
    expect(await within(run).findByText(/^Nothing listed/)).toHaveTextContent(
      /^Nothing listed$/,
    );
  });

  test.each([
    ["running", undefined],
    ["interrupted", "text-warning"],
    ["failed", "text-destructive"],
    ["stopped", undefined],
  ])("how a %s job ended has the tone %s", async (outcome, tone) => {
    serve({ runs: [makeRun({ outcome, counts: { imported: 1 } })] });
    renderPage();
    const run = await findRun(/^Import/);
    const word = within(run).getByText(new RegExp(`^${outcome}$`, "i"));
    // No tone of its own: the line's muted one, as in the activity popover.
    expect(word.className).toBe(tone ?? "");
    expect(word.parentElement).toHaveClass("text-muted-foreground");
  });

  test.each([
    ["running", "Importing", "1 importing"],
    ["interrupted", "Not confirmed", "1 album not confirmed"],
    ["done", "Not confirmed", "1 album not confirmed"],
  ])(
    "an album still being filed in a %s job reads %s",
    async (outcome, status, counted) => {
      serve({
        runs: [
          makeRun({ outcome, counts: { imported: 2, importing: 1 } }),
        ],
        items: () => [
          makeItem({ status: "importing", detail: "12 tracks" }),
          makeItem({ label: "Landed" }),
        ],
      });
      const user = userEvent.setup();
      renderPage();
      const run = await findRun(/^Import/);
      expect(within(run).getByText(/albums imported/)).toHaveTextContent(
        `2 albums imported · ${counted}`,
      );
      await user.click(
        within(run).getByRole("button", {
          name: `Show 2 imported albums, ${counted}`,
        }),
      );
      const [filing, landed] = await within(run).findAllByRole("listitem");
      expect(filing).toHaveTextContent(`Kamelot · Epica${status} · 12 tracks`);
      // A check mark would say what the words do not.
      const glyph = (el: Element | undefined) => el?.querySelector("svg")?.innerHTML;
      expect(glyph(filing)).not.toBe(glyph(landed));
      const fold = within(run).getByText(/albums imported/).closest(".grid");
      expect(fold?.querySelector("svg")).toHaveClass(
        outcome === "running" ? "text-success" : "text-muted-foreground",
      );
    },
  );

  test.each([
    [null, "A metadata source failed during this import."],
    ["HTTP 503", "A metadata source failed during this import. HTTP 503"],
  ])("a no-match blamed on a source, with detail %s", async (detail, second) => {
    serve({
      runs: [
        makeRun({
          problems: [
            makeItem({
              result: "attention",
              status: "no_match_source_down",
              detail,
            }),
          ],
        }),
      ],
    });
    renderPage();
    const run = await findRun(/^Import/);
    expect(within(run).getByText("No match")).toHaveClass("text-warning");
    const line = within(run).getByText(/^A metadata source failed/);
    expect(line.textContent).toBe(second);
    // The size of the second line in the app's other lists.
    expect(line).toHaveClass("text-sm", "text-muted-foreground");
  });

  test("each stored text is isolated from the words beside it", async () => {
    const problem = { result: "failed", status: "failed" } as const;
    serve({
      runs: [
        makeRun({
          subject: "subject",
          outcome: "failed",
          error: "error",
          counts: { imported: 1 },
          problems: [
            makeItem({ ...problem, label: "label", detail: "detail" }),
            makeItem({ ...problem, label: "linked", album_id: 3 }),
            makeItem({
              ...problem,
              kind: "connection",
              status: "connection_failed",
              label: "service",
              detail: "reason",
            }),
          ],
        }),
        makeRun({
          kind: "connection",
          subject: "Test",
          problems: [
            makeItem({
              ...problem,
              kind: "connection",
              status: "connection_failed",
              label: "Plex",
              detail: "Unauthorized",
            }),
          ],
        }),
      ],
      items: () => [makeItem({ label: "done", detail: "9 tracks" })],
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /^Show 1/ }));
    await screen.findByText("done");
    const isolated = Array.from(
      screen.getByRole("list", { name: "Jobs" }).querySelectorAll("bdi"),
      (el) => el.textContent,
    );
    expect(isolated).toEqual([
      "subject",
      "error",
      "label",
      "detail",
      "linked",
      "service",
      "reason",
      "done",
      "9 tracks",
      "Test",
      "Plex",
      "Unauthorized",
    ]);
  });

  test("an automatic job says so", async () => {
    serve({
      runs: [
        makeRun({ kind: "inbox", trigger: "automatic", subject: "Epica (2003)" }),
      ],
    });
    renderPage();
    const run = await findRun("Inbox · Epica (2003)");
    expect(run).toHaveTextContent("Automatic · Today");
  });

  test("a run past its cap says how many are not listed", async () => {
    serve({ runs: [makeRun({ counts: { imported: 21_500 }, unlisted: 1_500 })] });
    renderPage();
    const run = await findRun(/^Import/);
    expect(within(run).getByText("1,500 more not listed")).toBeInTheDocument();
  });

  test("a by-hand connection problem is one line", async () => {
    serve({
      runs: [
        makeRun({
          kind: "connection",
          subject: "Soulseek search",
          outcome: "failed",
          counts: { connection_failed: 1 },
          problems: [
            makeItem({
              kind: "connection",
              label: "slskd",
              result: "failed",
              status: "connection_failed",
              detail: "HTTP 502",
            }),
          ],
        }),
      ],
    });
    renderPage();
    const run = await findRun(
      "Soulseek search · slskd request failed · HTTP 502",
    );
    expect(run).toHaveTextContent(
      `Soulseek search · slskd request failed · HTTP 502Today ${CLOCK}`,
    );
    expect(run.textContent).toHaveLength(
      `Soulseek search · slskd request failed · HTTP 502Today ${CLOCK}`.length,
    );
    expect(within(run).queryByRole("button")).not.toBeInTheDocument();
    expect(within(run).queryByRole("list")).not.toBeInTheDocument();
  });

  test("an item with album_id links to the album and one without does not", async () => {
    serve({
      runs: [
        makeRun({
          problems: [
            makeItem({
              label: "Here",
              album_id: 42,
              result: "failed",
              status: "failed",
            }),
            // A track's id is not checked against the library: never a link.
            makeItem({
              label: "Gone",
              item_id: 42,
              result: "failed",
              status: "failed",
            }),
          ],
        }),
      ],
    });
    renderPage();
    const run = await findRun(/^Import/);
    expect(
      within(run)
        .getAllByRole("link")
        .map((link) => [link.textContent, link.getAttribute("href")]),
    ).toEqual([["Here", "/albums/42"]]);
    expect(within(run).getByText("Gone")).toBeInTheDocument();
  });

  test("an unknown status shows its raw word", async () => {
    serve({
      runs: [
        newer(
          makeRun({
            subject: "Something",
            counts: { never_answered: 1, still_importing: 1 },
            problems: [
              newer(makeItem({ result: "attention", status: "never_answered" }), {
                kind: "box_set",
              }),
              newer(makeItem({ label: "Other" }), { result: "on_hold" }),
            ],
          }),
          { kind: "tag_rewrite", trigger: "on_a_timer", outcome: "timed_out" },
        ),
      ],
    });
    renderPage();
    const run = await findRun("tag rewrite · Something");
    expect(run).toHaveTextContent("timed out · 2 problems · on a timer · Today");
    const [first, second] = within(run).getAllByRole("listitem");
    expect(first).toHaveTextContent("Kamelot · Epicanever answered");
    expect(second).toHaveTextContent("OtherImported");
    expect(within(run).getByText("1 still importing")).toBeInTheDocument();
  });

  test("a 2,000-character unbroken label does not widen the page", async () => {
    const long = "x".repeat(2_000);
    serve({
      runs: [
        makeRun({
          subject: long,
          error: long,
          outcome: "failed",
          problems: [
            makeItem({
              label: long,
              detail: long,
              album_id: 1,
              result: "failed",
              status: "failed",
            }),
            makeItem({
              kind: "connection",
              label: long,
              detail: long,
              result: "failed",
              status: "connection_failed",
            }),
          ],
        }),
      ],
    });
    renderPage();
    const run = await findRun(/^Import/);
    // jsdom has no layout, so this pins the classes: every element that holds
    // the text wraps it anywhere, which also lowers its min-content width.
    const holders = Array.from(run.querySelectorAll<HTMLElement>("*")).filter(
      (el) =>
        Array.from(el.childNodes).some(
          (node) =>
            node.nodeType === Node.TEXT_NODE && node.textContent?.includes(long),
        ),
    );
    expect(holders).toHaveLength(6);
    for (const holder of holders) {
      expect(holder.closest(".wrap-anywhere")).not.toBeNull();
      expect(holder.closest(".truncate, .whitespace-nowrap")).toBeNull();
    }
  });
});

describe("the figures", () => {
  test("say how much failed, waits and request failed", async () => {
    serve({
      summary: {
        available: true,
        failed_24h: 1_203,
        connection_problems_24h: 1,
        waiting_for_review: 2,
      },
      runs: [makeRun()],
    });
    renderPage();
    expect(
      await screen.findByRole("button", {
        name: "1,203 Failed Last 24 hours Show problems only",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "1 Connection problems Last 24 hours Show problems only",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "2 Waiting for review Now" }),
    ).toHaveAttribute("href", "/review");
  });

  test("go one under the other when a six-digit number has no room beside them", async () => {
    serve({ summary: { ...quiet, failed_24h: 125_000 }, runs: [makeRun()] });
    renderPage();
    const failed = await screen.findByRole("button", { name: /^125,000 Failed/ });
    // jsdom has no layout: this pins the one column and the width it ends at.
    expect(failed.parentElement).toHaveClass(
      "grid-cols-1",
      "@min-[18rem]:grid-cols-3",
    );
    expect(failed.parentElement?.parentElement).toHaveClass("@container");
  });

  test.each([/Failed/, /Connection problems/])(
    "%s turns on Problems only",
    async (name) => {
      const asked = serve({ runs: [makeRun()] });
      const user = userEvent.setup();
      const router = renderPage();
      await user.click(await screen.findByRole("button", { name }));
      expect(screen.getByRole("switch", { name: "Problems only" })).toBeChecked();
      expect(router.state.location.search).toBe("?problems=1");
      await waitFor(() =>
        expect(asked.runs).toEqual(["0+30 problems=false", "0+30 problems=true"]),
      );
    },
  );
});

describe("the list", () => {
  const many = () =>
    Array.from({ length: 75 }, (_, i) => makeRun({ subject: `Job ${i + 1}` }));

  test("Show more asks for thirty more runs", async () => {
    const asked = serve({ runs: many() });
    const user = userEvent.setup();
    const router = renderPage();

    await user.click(
      await screen.findByRole("button", { name: "Show more jobs (45 left)" }),
    );
    // The first page stays on screen while the longer one is read.
    expect(screen.getByText(/Job 30$/)).toBeInTheDocument();
    expect(await screen.findByText(/Job 60$/)).toBeInTheDocument();
    expect(asked.runs).toEqual(["0+30 problems=false", "0+60 problems=false"]);
    expect(router.state.location.search).toBe("?shown=60");
    expect(
      screen.getByRole("heading", { level: 3, name: /Job 31$/ }),
    ).toHaveFocus();

    await user.click(
      screen.getByRole("button", { name: "Show more jobs (15 left)" }),
    );
    expect(await screen.findByText(/Job 75$/)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Show more/ }),
    ).not.toBeInTheDocument();

    // One step back leaves the page, however often the view changed.
    await act(() => router.navigate(-1));
    expect(screen.getByText("elsewhere")).toBeInTheDocument();
  });

  test("the jobs' Show more is as tall as Find music's, a job's own is small", async () => {
    const problems = Array.from({ length: 50 }, () =>
      makeItem({ result: "failed", status: "failed" }),
    );
    serve({ runs: [makeRun({ problems, problem_total: 60 }), ...many()] });
    renderPage();
    expect(
      await screen.findByRole("button", { name: /^Show more jobs/ }),
    ).toHaveAttribute("data-size", "default");
    expect(
      screen.getByRole("button", { name: /^Show more problems/ }),
    ).toHaveAttribute("data-size", "sm");
  });

  test("a failed Show more keeps the jobs, the button and the address", async () => {
    serve({ runs: many() });
    const user = userEvent.setup();
    const router = renderPage();
    const more = await screen.findByRole("button", {
      name: "Show more jobs (45 left)",
    });
    server.use(
      http.get(RUNS_URL, () => new HttpResponse(null, { status: 500 }), {
        once: true,
      }),
    );
    await user.click(more);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Couldn’t load more\.$/,
    );
    // jsdom has no layout, so this pins the classes: under a centred button the
    // message cannot push it sideways.
    expect(more.parentElement).toContainElement(screen.getByRole("alert"));
    expect(more.parentElement).toHaveClass("flex-col", "items-center");
    expect(screen.getByText(/Job 30$/)).toBeInTheDocument();
    expect(more).toBeInTheDocument();
    expect(more).toHaveFocus();
    expect(router.state.location.search).toBe("");

    await user.click(more);
    expect(await screen.findByText(/Job 60$/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("a longer list that arrives after Problems only was pressed does not undo it", async () => {
    serve({ runs: many() });
    const user = userEvent.setup();
    const router = renderPage();
    const more = await screen.findByRole("button", {
      name: "Show more jobs (45 left)",
    });
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let answered = false;
    server.use(
      http.get(
        RUNS_URL,
        async () => {
          await held;
          answered = true;
          return HttpResponse.json({ total: 0, runs: [] });
        },
        { once: true },
      ),
    );
    await user.click(more);
    await user.click(screen.getByRole("switch", { name: "Problems only" }));
    expect(router.state.location.search).toBe("?problems=1");
    release();
    await waitFor(() => expect(answered).toBe(true));
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(router.state.location.search).toBe("?problems=1");
  });

  test("until the other view arrives, its Show more does nothing and keeps the focus", async () => {
    const all = many();
    serve({ runs: all });
    const user = userEvent.setup();
    const router = renderPage("/settings/activity?shown=60");
    await screen.findByText(/Job 60$/);
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get(RUNS_URL, async ({ request }) => {
        await held;
        const limit = Number(new URL(request.url).searchParams.get("limit"));
        return HttpResponse.json({ total: 50, runs: all.slice(0, limit) });
      }),
    );
    await user.click(screen.getByRole("switch", { name: "Problems only" }));
    // Still the other view's count. Sixty of these fifty would take the button
    // away with the focus on it, and no row would be new.
    await user.click(
      screen.getByRole("button", { name: "Show more jobs (15 left)" }),
    );
    release();
    expect(
      await screen.findByRole("button", { name: "Show more jobs (20 left)" }),
    ).toHaveFocus();
    expect(router.state.location.search).toBe("?problems=1");
  });

  test("Problems only hides the successes and keeps what is not listed", async () => {
    serve({
      runs: [
        makeRun({
          counts: { imported: 12, sent_to_review: 1 },
          problems: [makeItem({ result: "attention", status: "sent_to_review" })],
          unlisted: 5,
        }),
      ],
    });
    renderPage("/settings/activity?problems=1");
    const run = await findRun(/^Import/);
    expect(within(run).getByText("Sent to review")).toBeInTheDocument();
    expect(within(run).getByText("5 more not listed")).toBeInTheDocument();
    expect(within(run).queryByText(/albums imported/)).not.toBeInTheDocument();
    expect(within(run).queryByRole("button")).not.toBeInTheDocument();
  });

  test.each([
    ["interrupted", ["1 album not confirmed"]],
    // Still being filed: nothing to say about it yet.
    ["running", []],
  ])("Problems only, with an album an %s job never confirmed, says %j", async (outcome, says) => {
    serve({
      runs: [makeRun({ outcome, counts: { imported: 12, importing: 1 } })],
    });
    renderPage("/settings/activity?problems=1");
    const run = await findRun(/^Import/);
    // The whole line, so "12 albums imported" is not on it.
    const lines = within(run).queryAllByText(/not confirmed|import(ed|ing)/);
    expect(lines.map((line) => line.textContent)).toEqual(says);
    for (const line of lines) {
      const glyph = line.closest(".grid")?.querySelector("svg");
      expect(glyph).toHaveClass("text-muted-foreground");
    }
    expect(within(run).queryByRole("button")).not.toBeInTheDocument();
  });

  test("Problems only is sent to the server and kept in the URL", async () => {
    const asked = serve({ runs: many() });
    const user = userEvent.setup();
    const router = renderPage("/settings/activity?problems=1&shown=60");

    const toggle = await screen.findByRole("switch", { name: "Problems only" });
    expect(toggle).toBeChecked();
    expect(asked.runs).toEqual(["0+60 problems=true"]);

    // Another view starts at the top again.
    await user.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(router.state.location.search).toBe("");
    await waitFor(() =>
      expect(asked.runs).toEqual(["0+60 problems=true", "0+30 problems=false"]),
    );
  });

  test.each([
    ["-3", "0+30"],
    ["abc", "0+30"],
    ["31", "0+60"],
    ["Infinity", "0+30"],
  ])("?shown=%s asks for %s", async (shown, range) => {
    const asked = serve({ runs: [makeRun()] });
    renderPage(`/settings/activity?shown=${shown}`);
    await findRun(/^Import/);
    expect(asked.runs).toEqual([`${range} problems=false`]);
  });
});

describe("what is read, and when", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  test("coming back reads the figures and the jobs at once, however fresh the last read", async () => {
    const summary = { ...quiet };
    const runs = [makeRun({ subject: "Before" })];
    const asked = serve({ summary, runs });
    // The app's own client: it calls every read fresh for 30 seconds.
    const router = renderPage(undefined, createAppQueryClient());
    await findRun("Import · Before");

    await act(() => router.navigate("/elsewhere"));
    runs.unshift(
      makeRun({ subject: "Since", outcome: "running", finished_at: null }),
    );
    summary.failed_24h = 2;
    await act(() => router.navigate("/settings/activity"));
    expect(await findRun("Import · Since")).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: /^2 Failed/ }),
    ).toBeInTheDocument();
    expect(asked.runs).toEqual(["0+30 problems=false", "0+30 problems=false"]);
  });

  test("Show more never brings back a longer list read before the one on screen", async () => {
    // The clock only: each step below is a wait, and no poll comes in between.
    vi.useFakeTimers({ toFake: ["Date"] });
    const start = Date.now();
    const runs = Array.from({ length: 75 }, (_, i) =>
      makeRun({ subject: `Job ${i + 1}` }),
    );
    const asked = serve({ runs });
    const user = userEvent.setup();
    renderPage();
    const more = { name: /^Show more jobs/ };
    const toggle = { name: "Problems only" };

    await screen.findByRole("button", more);
    vi.setSystemTime(start + 20_000);
    await user.click(screen.getByRole("button", more));
    await screen.findByText(/Job 60$/);

    await user.click(screen.getByRole("switch", toggle));
    await waitFor(() => expect(asked.runs).toHaveLength(3));
    runs.unshift(makeRun({ subject: "Since", outcome: "running", finished_at: null }));
    vi.setSystemTime(start + 35_000);
    await user.click(screen.getByRole("switch", toggle));
    await findRun("Import · Since");

    await user.click(await screen.findByRole("button", more));
    await screen.findByText(/Job 59$/);
    expect(await findRun("Import · Since")).toBeInTheDocument();
    // Read for the press, and not again for the page that shows it.
    expect(asked.runs.slice(3)).toEqual([
      "0+30 problems=false",
      "0+60 problems=false",
    ]);
  });
});

describe("a running job", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  test("an opened list is read once more when its job ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const run = makeRun({
      id: 7,
      outcome: "running",
      finished_at: null,
      counts: { importing: 1 },
    });
    const runs = [run];
    let status = "importing";
    const asked = serve({ runs, items: () => [makeItem({ id: 1, status })] });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderPage();
    const section = await findRun(/^Import/);
    // A second behind the jobs' own poll, so the end is seen before the list's.
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    await user.click(
      within(section).getByRole("button", { name: "Show 1 importing" }),
    );
    expect(await within(section).findByRole("listitem")).toHaveTextContent(
      "Kamelot · EpicaImporting",
    );
    const reads = asked.items.length;

    runs[0] = {
      ...run,
      outcome: "done",
      finished_at: today(48),
      counts: { imported: 1 },
    };
    status = "imported";
    await act(() => vi.advanceTimersByTimeAsync(2_000));
    await waitFor(() =>
      expect(within(section).getByRole("listitem")).toHaveTextContent(
        "Kamelot · EpicaImported",
      ),
    );
    expect(asked.items).toHaveLength(reads + 1);
    // Once: its lines cannot change any more.
    await act(() => vi.advanceTimersByTimeAsync(9_000));
    expect(asked.items).toHaveLength(reads + 1);
  });

  test("its problems stay at ten until Show more, and stay open when it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const problems = Array.from({ length: 14 }, (_, i) =>
      makeItem({ label: `Problem ${i + 1}`, result: "failed", status: "failed" }),
    );
    const run = makeRun({
      id: 7,
      outcome: "running",
      finished_at: null,
      problems: problems.slice(0, 9),
    });
    const runs = [run];
    const asked = serve({ runs, items: () => problems });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderPage();
    const section = await findRun(/^Import/);
    const rows = () => within(section).getAllByRole("listitem");
    expect(rows()).toHaveLength(9);

    runs[0] = { ...run, problems, problem_total: 14 };
    await act(() => vi.advanceTimersByTimeAsync(3_000));
    const more = await within(section).findByRole("button", {
      name: "Show more problems (4 left)",
    });
    expect(rows()).toHaveLength(10);
    await user.click(more);
    expect(await within(section).findByText("Problem 14")).toBeInTheDocument();
    expect(within(section).getByText("Problem 11").closest("li")).toHaveFocus();
    expect(asked.items).toEqual(["7 problem 0+30"]);

    // The last read, for the job's end, fails: what came with the job is left.
    let failed = 0;
    server.use(
      http.get(ITEMS_URL, () => {
        failed += 1;
        return new HttpResponse(null, { status: 500 });
      }),
    );
    runs[0] = { ...runs[0], outcome: "done", finished_at: today(48) };
    await act(() => vi.advanceTimersByTimeAsync(3_000));
    await waitFor(() => expect(section).not.toHaveTextContent("Running"));
    await waitFor(() => expect(failed).toBeGreaterThan(0));
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(rows()).toHaveLength(14);
  });

  test("an opened problems list counts what is left from its own read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const problems = Array.from({ length: 14 }, (_, i) =>
      makeItem({ label: `Problem ${i + 1}`, result: "failed", status: "failed" }),
    );
    const run = makeRun({
      id: 7,
      outcome: "running",
      finished_at: null,
      problems,
      problem_total: 14,
    });
    const runs = [run];
    serve({ runs, items: () => problems });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderPage();
    const section = await findRun(/^Import/);
    await user.click(
      within(section).getByRole("button", { name: "Show more problems (4 left)" }),
    );
    expect(await within(section).findByText("Problem 14")).toBeInTheDocument();

    // The jobs' read already counts a fifteenth problem; the list's read does not.
    runs[0] = { ...run, problem_total: 15 };
    await act(() => vi.advanceTimersByTimeAsync(3_000));
    await waitFor(() => expect(section).toHaveTextContent("15 problems"));
    expect(within(section).getAllByRole("listitem")).toHaveLength(14);
    expect(
      within(section).queryByRole("button", { name: /^Show more problems/ }),
    ).not.toBeInTheDocument();
  });

  test("a running job reads Running and is polled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const run = makeRun({
      outcome: "running",
      finished_at: null,
      counts: { imported: 1 },
    });
    const runs = [run];
    const asked = serve({ runs });
    renderPage();

    const section = await findRun(/^Import/);
    expect(section).toHaveTextContent(
      `Import · New musicRunning · Today ${CLOCK}1 album imported`,
    );

    runs[0] = { ...run, outcome: "done", finished_at: today(48), counts: { imported: 2 } };
    await act(() => vi.advanceTimersByTimeAsync(3_000));
    await waitFor(() => expect(section).toHaveTextContent("2 albums imported"));
    expect(section).not.toHaveTextContent("Running");
    const reads = asked.runs.length;

    // Nothing runs now, so the fast reads stop.
    await act(() => vi.advanceTimersByTimeAsync(9_000));
    expect(asked.runs).toHaveLength(reads);
    await act(() => vi.advanceTimersByTimeAsync(21_000));
    await waitFor(() => expect(asked.runs).toHaveLength(reads + 1));
  });
});

describe("loading", () => {
  test("the bones hold the figures' own lines and the switch's row", async () => {
    serve({ runs: [makeRun()] });
    renderPage();
    const bones = Array.from(
      document.querySelectorAll<HTMLElement>("[data-slot=skeleton]"),
    );
    // Same box, same text, so the same height at every width.
    const lines = (el: Element) =>
      Array.from(el.querySelectorAll(":scope > span:not(.sr-only)"), (line) => [
        line.textContent,
        line.className,
      ]);
    const held = bones.slice(0, 3).map(lines);
    const switchBone = bones[3];
    expect(switchBone).toHaveClass("h-5", "w-32");
    expect(switchBone?.parentElement).toHaveClass("gap-3");

    const failed = await screen.findByRole("button", { name: /^0 Failed/ });
    expect(held).toEqual(Array.from(failed.parentElement!.children, lines));
    for (const box of [...bones.slice(0, 3), ...failed.parentElement!.children]) {
      expect(box).toHaveClass("rounded-xl", "p-2", "@sm:p-3");
    }
    // Quieter than the number, as the Overview's figures.
    expect(within(failed).getByText("Failed")).toHaveClass("text-muted-foreground");
  });
});

describe("nothing to list", () => {
  test("the empty state is one sentence", async () => {
    serve({});
    renderPage();
    const line = await screen.findByText("Jobs show up here once they run.");
    expect(line.closest("[data-slot=empty-state]")).toHaveTextContent(
      /^Jobs show up here once they run\.$/,
    );
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });

  test("no problems says so, and the switch is there to go back", async () => {
    serve({});
    renderPage("/settings/activity?problems=1");
    expect(await screen.findByText("No problems")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Problems only" })).toBeChecked();
  });

  test("an unavailable store shows one line naming MUSICDROP_ACTIVITY_DIR", async () => {
    serve({ summary: { ...quiet, available: false, waiting_for_review: 2 } });
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^History is unavailable\. Check MUSICDROP_ACTIVITY_DIR\.$/,
    );
    // Its zeros would read as "nothing failed".
    expect(screen.queryByText("Failed")).not.toBeInTheDocument();
    expect(screen.queryByText(/Jobs show up here/)).not.toBeInTheDocument();
  });

  test("says it is loading, then offers a retry when the list cannot be read", async () => {
    serve({ runs: [makeRun()] });
    server.use(
      http.get(RUNS_URL, () => new HttpResponse(null, { status: 500 }), {
        once: true,
      }),
    );
    const user = userEvent.setup();
    renderPage();
    expect(screen.getByText("Loading activity…")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t load activity.",
    );
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await findRun(/^Import/)).toBeInTheDocument();
  });
});

describe("the switch between History and Log", () => {
  const view = (name: string) =>
    within(screen.getByRole("group", { name: "View" })).getByRole("button", { name });

  test("?view=log opens the Log, with its own line and none of the history's requests", async () => {
    const asked = serve({ runs: [makeRun()] });
    serveLog([logLine(1)]);
    renderPage("/settings/activity?view=log");
    expect(await screen.findByText("Line 1")).toBeInTheDocument();
    expect(view("Log")).toHaveAttribute("aria-pressed", "true");
    expect(view("History")).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.getByText("What MusicDrop wrote to its log, newest first."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/kept for 90 days/)).not.toBeInTheDocument();
    expect(asked.runs).toEqual([]);
  });

  test.each(["/settings/activity", "/settings/activity?view=other"])(
    "%s opens the history and does not read the log",
    async (entry) => {
      serve({ runs: [makeRun()] });
      const asked = serveLog([logLine(1)]);
      renderPage(entry);
      await findRun(/^Import/);
      expect(view("History")).toHaveAttribute("aria-pressed", "true");
      expect(
        screen.getByText("What each job did, kept for 90 days."),
      ).toBeInTheDocument();
      expect(asked).toEqual([]);
    },
  );

  test("keeps Problems only, drops the length, and Back returns to what was there", async () => {
    const problems = [makeItem({ result: "failed", status: "failed" })];
    serve({ runs: [makeRun({ problems })] });
    serveLog([logLine(1, { level: "ERROR" })]);
    const user = userEvent.setup();
    const router = renderPage("/settings/activity?problems=1&shown=60");
    await findRun(/^Import/);

    await user.click(view("Log"));
    expect(await screen.findByText("Line 1")).toBeInTheDocument();
    expect(router.state.location.search).toBe("?problems=1&view=log");
    expect(screen.getByRole("switch", { name: "Problems only" })).toBeChecked();
    expect(view("Log")).toHaveFocus();

    await act(() => router.navigate(-1));
    expect(await findRun(/^Import/)).toBeInTheDocument();
    expect(router.state.location.search).toBe("?problems=1&shown=60");

    await act(() => router.navigate(1));
    await user.click(view("History"));
    expect(router.state.location.search).toBe("?problems=1");
  });

  test("pressing the view on screen, or the filter, adds no step to Back", async () => {
    serve({});
    serveLog([logLine(1)]);
    const user = userEvent.setup();
    const router = renderPage("/settings/activity?view=log");
    await screen.findByText("Line 1");
    await user.click(view("Log"));
    await user.click(screen.getByRole("switch", { name: "Problems only" }));
    expect(await screen.findByText("No problems")).toBeInTheDocument();
    expect(router.state.location.search).toBe("?view=log&problems=1");
    await act(() => router.navigate(-1));
    expect(screen.getByText("elsewhere")).toBeInTheDocument();
  });

  test("the Log works while the history is unavailable", async () => {
    serve({ summary: { ...quiet, available: false } });
    serveLog([logLine(1)]);
    const user = userEvent.setup();
    renderPage();
    await screen.findByText(/History is unavailable/);
    await user.click(view("Log"));
    expect(await screen.findByText("Line 1")).toBeInTheDocument();
    expect(screen.queryByText(/History is unavailable/)).not.toBeInTheDocument();
  });
});
