import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import { LogView } from "@/pages/settings/activity/LogView";
import { lineTime } from "@/pages/settings/activity/activityTime";
import {
  failNextLogRead,
  holdNextLogRead,
  LOG_URL,
  logLine,
  logLines,
  serveLog,
} from "@/test/activityLog";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

const OLDER = { name: "Show older lines" };
const REFRESH = { name: "Refresh" };

function renderLog(route = "/?view=log") {
  renderWithProviders(<LogView />, { route });
}

async function rows(): Promise<HTMLElement[]> {
  const list = await screen.findByRole("list", { name: "Log" });
  return within(list).getAllByRole("listitem");
}

/** A row's text as it is, line breaks included. */
function textOf(row: HTMLElement | undefined): string | null | undefined {
  return row?.querySelector(".font-mono")?.textContent;
}

describe("a line", () => {
  test.each([
    ["INFO", "Info", null],
    ["WARNING", "Warning", "text-warning"],
    ["ERROR", "Error", "text-destructive"],
    ["CRITICAL", "Critical", "text-destructive"],
  ] as const)("%s reads %s, with its time and its logger", async (level, word, tone) => {
    const line = logLine(1, { level, logger: "app.beets.lyrics", text: "No lyrics" });
    serveLog([line]);
    renderLog();
    const [row] = await rows();
    const label = within(row!).getByText(word);
    if (tone === null) expect(label).not.toHaveAttribute("class");
    else expect(label).toHaveClass(tone);
    const time = row!.querySelector("time");
    expect(time).toHaveAttribute("dateTime", line.at);
    expect(time).toHaveTextContent(lineTime(line.at).replaceAll(/\s/g, " "));
    expect(within(row!).getByText(/app\.beets\.lyrics$/)).toBeInTheDocument();
    expect(textOf(row)).toBe("No lyrics");
  });

  test("text is text, whatever it holds", async () => {
    const text = '<img src=x onerror="alert(1)"> \\x1b[31mred';
    serveLog([logLine(1, { text })]);
    renderLog();
    const [row] = await rows();
    expect(textOf(row)).toBe(text);
    expect(row!.querySelector("img")).toBeNull();
  });

  test("six lines are all shown, indented as they were written", async () => {
    const text = "one\n  two\n    three\nfour\nfive\nsix";
    serveLog([logLine(1, { text })]);
    renderLog();
    const [row] = await rows();
    expect(textOf(row)).toBe(text);
    // jsdom has no layout, so these pin the classes that keep the indentation
    // and break a long path.
    expect(row!.querySelector(".font-mono")).toHaveClass(
      "whitespace-pre-wrap",
      "wrap-anywhere",
    );
    expect(within(row!).queryByRole("button")).not.toBeInTheDocument();
  });

  test.each([7, 40])("%i lines show the first and the last with the gap marked, and open", async (count) => {
    const all = Array.from({ length: count }, (_, i) => `  line ${i + 1}`);
    serveLog([logLine(1, { text: all.join("\n") })]);
    const user = userEvent.setup();
    renderLog();
    const [row] = await rows();
    expect(textOf(row)).toBe(`  line 1\n…\n  line ${count}`);

    const show = within(row!).getByRole("button", { name: `Show all (${count} lines)` });
    expect(show).toHaveAttribute("aria-expanded", "false");
    // Which record it opens, for someone moving from button to button.
    expect(show).toHaveAccessibleDescription(/^Info.*app\.main$/);
    // Above what it opens, so Hide does not pull the page from under the
    // reader; and in the small line's tone, as the app's other Show / Hide.
    const text = row!.querySelector(".font-mono")!;
    expect(
      show.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(show.parentElement).toHaveClass("text-muted-foreground");
    await user.click(show);
    expect(textOf(row)).toBe(all.join("\n"));

    const hide = within(row!).getByRole("button", { name: "Hide" });
    expect(hide).toHaveAttribute("aria-expanded", "true");
    expect(hide).toHaveFocus();
    await user.click(hide);
    expect(textOf(row)).toBe(`  line 1\n…\n  line ${count}`);
  });
});

describe("Show older", () => {
  test("adds the next page under the first and moves to its first line, to the end", async () => {
    const lines = logLines(120);
    const asked = serveLog(lines);
    const user = userEvent.setup();
    renderLog();
    expect(await rows()).toHaveLength(50);

    const older = screen.getByRole("button", OLDER);
    expect(older).toHaveTextContent(/^Show older$/);
    await user.click(older);
    await waitFor(async () => expect(await rows()).toHaveLength(100));
    expect(new URLSearchParams(asked[1]).get("before")).toBe(lines[49]!.id);
    expect((await rows())[50]).toHaveFocus();
    expect((await rows())[50]).toHaveTextContent(/Line 70$/);

    // The last page takes the button away, and the focus still lands on a line.
    await user.click(screen.getByRole("button", OLDER));
    await waitFor(async () => expect(await rows()).toHaveLength(120));
    expect((await rows())[100]).toHaveFocus();
    expect(screen.queryByRole("button", OLDER)).not.toBeInTheDocument();
  });

  test("that fails keeps the lines and the button, and another press reads them", async () => {
    serveLog(logLines(60));
    const user = userEvent.setup();
    renderLog();
    await rows();
    const older = screen.getByRole("button", OLDER);
    failNextLogRead();
    await user.click(older);
    expect(await screen.findByRole("alert")).toHaveTextContent(/^Couldn’t load more\.$/);
    expect(await rows()).toHaveLength(50);
    expect(older).toHaveFocus();
    expect(older).not.toHaveAttribute("aria-disabled");

    await user.click(older);
    await waitFor(async () => expect(await rows()).toHaveLength(60));
    expect((await rows())[50]).toHaveFocus();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("keeps Refresh from cutting it short", async () => {
    const asked = serveLog(logLines(60));
    const user = userEvent.setup();
    renderLog();
    await rows();
    const release = holdNextLogRead();
    await user.click(screen.getByRole("button", OLDER));
    const refresh = screen.getByRole("button", REFRESH);
    await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "true"));
    await user.click(refresh);
    release();
    await waitFor(async () => expect(await rows()).toHaveLength(60));
    expect(refresh).not.toHaveAttribute("aria-disabled");
    // The first page and the older one; the press in between asked for nothing.
    expect(asked).toHaveLength(2);
  });

  test("that finds the log unreadable says so above the lines it has", async () => {
    serveLog(logLines(60));
    const user = userEvent.setup();
    renderLog();
    await rows();
    server.use(
      http.get(LOG_URL, () =>
        HttpResponse.json({ available: false, write_failed: false, lines: [], older: null }),
      ),
    );
    await user.click(screen.getByRole("button", OLDER));
    expect(await screen.findByRole("alert")).toHaveTextContent(/^The log is unavailable\./);
    expect(await rows()).toHaveLength(50);
  });
});

describe("Refresh", () => {
  test("reads again and keeps the focus", async () => {
    const lines = logLines(2);
    serveLog(lines);
    const user = userEvent.setup();
    renderLog();
    expect(await rows()).toHaveLength(2);
    lines.unshift(logLine(3));
    const refresh = screen.getByRole("button", REFRESH);
    await user.click(refresh);
    await waitFor(async () => expect(await rows()).toHaveLength(3));
    expect((await rows())[0]).toHaveTextContent(/Line 3$/);
    expect(refresh).toHaveFocus();
  });

  test("leaves the record that was opened open, and no other", async () => {
    const text = (n: number) =>
      Array.from({ length: 9 }, (_, i) => `record ${n} line ${i + 1}`).join("\n");
    // Written within one microsecond, so all of them share an `at`.
    const lines = [2, 1].map((n) => logLine(n, { text: text(n) }));
    serveLog(lines);
    const user = userEvent.setup();
    renderLog();
    const [, last] = await rows();
    await user.click(within(last!).getByRole("button", { name: "Show all (9 lines)" }));
    lines.unshift(logLine(3, { text: text(3) }));
    await user.click(screen.getByRole("button", REFRESH));
    await waitFor(async () => expect(await rows()).toHaveLength(3));
    expect((await rows()).map((row) => textOf(row))).toEqual([
      "record 3 line 1\n…\nrecord 3 line 9",
      "record 2 line 1\n…\nrecord 2 line 9",
      text(1),
    ]);
  });

  test("that fails keeps the lines and says so, until the next one starts", async () => {
    serveLog(logLines(2));
    const user = userEvent.setup();
    renderLog();
    await rows();
    const refresh = screen.getByRole("button", REFRESH);
    failNextLogRead();
    await user.click(refresh);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Couldn’t refresh\.$/);
    expect(refresh.parentElement).toContainElement(alert);
    expect(await rows()).toHaveLength(2);

    const release = holdNextLogRead();
    await user.click(refresh);
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    release();
    await waitFor(() => expect(refresh).not.toHaveAttribute("aria-disabled"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("after a failed Show older does not call itself failed while it reads", async () => {
    serveLog(logLines(60));
    const user = userEvent.setup();
    renderLog();
    await rows();
    failNextLogRead();
    await user.click(screen.getByRole("button", OLDER));
    await screen.findByText("Couldn’t load more.");
    expect(screen.queryByText("Couldn’t refresh.")).not.toBeInTheDocument();
    const release = holdNextLogRead();
    const refresh = screen.getByRole("button", REFRESH);
    await user.click(refresh);
    await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "true"));
    expect(screen.queryByText("Couldn’t refresh.")).not.toBeInTheDocument();
    release();
    await waitFor(() => expect(refresh).not.toHaveAttribute("aria-disabled"));
  });

  test("keeps Show older from cutting it short", async () => {
    const asked = serveLog(logLines(60));
    const user = userEvent.setup();
    renderLog();
    await rows();
    const release = holdNextLogRead();
    await user.click(screen.getByRole("button", REFRESH));
    const older = screen.getByRole("button", OLDER);
    await waitFor(() => expect(older).toHaveAttribute("aria-disabled", "true"));
    await user.click(older);
    release();
    await waitFor(() => expect(older).not.toHaveAttribute("aria-disabled"));
    expect(await rows()).toHaveLength(50);
    expect(asked).toHaveLength(2);
  });
});

describe("Problems only", () => {
  test("leaves warnings and errors, keeps the focus and is in the address", async () => {
    const asked = serveLog([
      logLine(3, { level: "ERROR" }),
      logLine(2),
      logLine(1, { level: "WARNING" }),
    ]);
    const user = userEvent.setup();
    renderLog();
    expect(await rows()).toHaveLength(3);
    const toggle = screen.getByRole("switch", { name: "Problems only" });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await waitFor(async () => expect(await rows()).toHaveLength(2));
    expect(toggle).toBeChecked();
    expect(toggle).toHaveFocus();
    expect(asked).toEqual(["?problems_only=false", "?problems_only=true"]);
    await user.click(toggle);
    await waitFor(async () => expect(await rows()).toHaveLength(3));
  });

  test("drops what Show older said about the other list", async () => {
    serveLog(logLines(60, { level: "ERROR" }));
    const user = userEvent.setup();
    renderLog();
    await rows();
    const settled = () =>
      waitFor(() =>
        expect(screen.getByRole("button", REFRESH)).not.toHaveAttribute("aria-disabled"),
      );
    // Both lists are in the cache first, so the other one is there at once and
    // no bones come between them.
    await user.click(screen.getByRole("switch"));
    expect(await rows()).toHaveLength(50);
    await settled();
    await user.click(screen.getByRole("switch"));
    await settled();

    failNextLogRead();
    await user.click(screen.getByRole("button", OLDER));
    await screen.findByText("Couldn’t load more.");
    await user.click(screen.getByRole("switch"));
    expect(await rows()).toHaveLength(50);
    expect(screen.queryByText("Couldn’t load more.")).not.toBeInTheDocument();
    await settled();
  });
});

describe("states", () => {
  test("says it is loading, then offers a retry when nothing could be read", async () => {
    serveLog(logLines(1));
    failNextLogRead();
    const user = userEvent.setup();
    renderLog();
    expect(screen.getByText("Loading the log…")).toBeInTheDocument();
    expect(document.querySelector("[data-slot=skeleton]")).toBeInTheDocument();
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Couldn’t load the log.")).toBeInTheDocument();
    expect(screen.queryByText("Couldn’t refresh.")).not.toBeInTheDocument();
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await rows()).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("an unavailable log says only that", async () => {
    serveLog([], { available: false });
    renderLog();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^The log is unavailable\. Check MUSICDROP_ACTIVITY_DIR\.$/,
    );
    expect(screen.queryByText("Nothing logged yet.")).not.toBeInTheDocument();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  test("lines that could not be saved are said above the list", async () => {
    serveLog(logLines(1), { write_failed: true });
    renderLog();
    const [row] = await rows();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(/^Some lines could not be saved\. Check free space\.$/);
    expect(
      alert.compareDocumentPosition(row!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  test("lines lost after the first page was read are said too", async () => {
    const state = { write_failed: false };
    serveLog(logLines(60), state);
    const user = userEvent.setup();
    renderLog();
    await rows();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    state.write_failed = true;
    await user.click(screen.getByRole("button", OLDER));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Some lines could not be saved\./,
    );
    expect(await rows()).toHaveLength(60);
  });

  test.each(["/?view=log", "/?view=log&problems=1"])(
    "%s with nothing in it and lines lost says only that lines were lost",
    async (route) => {
      serveLog([], { write_failed: true });
      renderLog(route);
      expect(await screen.findByRole("alert")).toHaveTextContent(
        /^Some lines could not be saved\. Check free space\.$/,
      );
      // The lines that are missing may be the problems.
      expect(screen.queryByText("No problems")).not.toBeInTheDocument();
      expect(screen.queryByText("Nothing logged yet.")).not.toBeInTheDocument();
    },
  );

  test.each([
    ["/?view=log", "Nothing logged yet."],
    ["/?view=log&problems=1", "No problems"],
  ])("%s with nothing in it reads %s", async (route, sentence) => {
    serveLog(route.includes("problems") ? logLines(1) : []);
    renderLog(route);
    const title = await screen.findByText(sentence);
    expect(title.closest("[data-slot=empty-state]")).toHaveTextContent(sentence);
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });
});
