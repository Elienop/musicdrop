import { focusManager, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router";
import { afterEach, describe, expect, test } from "vitest";

import { createAppQueryClient } from "@/api/queryClient";
import type { components } from "@/api/schema";
import { useSaveSlskdSettings } from "@/api/useSlskd";
import { CONNECTION_POLL_MS, DOWNLOADS_POLL_MS } from "@/api/useSoulseek";
import { SEGMENT_SEP as SEP } from "@/lib/format";
import { FindMusicPage } from "@/pages/find/FindMusicPage";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

type Person = components["schemas"]["SoulseekPerson"];
type File = components["schemas"]["SoulseekFile"];
type Folder = components["schemas"]["SoulseekFolder"];
type Status = components["schemas"]["SoulseekConnection"]["status"];
type Downloads = components["schemas"]["SoulseekDownloads"];
type Transfer = components["schemas"]["SoulseekTransfer"];

const ORIGIN = window.location.origin;
const CONNECTION = `${ORIGIN}/api/slskd/connection`;
const SEARCH = `${ORIGIN}/api/find/soulseek`;
const FOLDER = `${ORIGIN}/api/find/soulseek/folder`;
const DOWNLOADS = `${ORIGIN}/api/find/soulseek/downloads`;

const XMAS = String.raw`music\Xmas`;

function file(name: string, overrides: Partial<File> = {}): File {
  return {
    name,
    size: 7_890_000,
    length: 205,
    bit_rate: 320,
    bit_depth: null,
    sample_rate: null,
    is_variable_bit_rate: false,
    ...overrides,
  };
}

function person(username: string, overrides: Partial<Person> = {}): Person {
  return {
    username,
    upload_speed: 17_370_000,
    free_slot: true,
    queue_length: 0,
    folders: [{ path: XMAS, files: [file("Tino Rossi - Petit Papa Noël.mp3")] }],
    ...overrides,
  };
}

function transfer(name: string, state: Transfer["state"], overrides: Partial<Transfer> = {}): Transfer {
  return {
    id: `${name}-id`,
    name,
    size: 1_000_000,
    state,
    percent: 0,
    speed: 0,
    ended_at: null,
    ...overrides,
  };
}

/** Wait, in real time, inside `act`: for "nothing more happens" checks. */
async function pause(ms: number) {
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)));
}

/** A handler that holds its answer until `release()` is called. */
function gate() {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { held, release };
}

/** slskd set up and connected (or `statuses` in turn, the last one kept), a
 * search answering `people`, and slskd's downloads list (`lists` in turn, the
 * last one kept; empty by default). Each handler counts what it was sent. */
function serve({
  statuses = ["connected"] as (Status | 409)[],
  people = [person("hongkongfooey")],
  folder,
  held,
  lists = [{ people: [], active: false }],
}: {
  statuses?: (Status | 409)[];
  people?: Person[];
  folder?: Folder;
  held?: Promise<void>;
  lists?: Downloads[];
} = {}) {
  const calls = {
    connection: 0,
    connect: 0,
    disconnect: 0,
    search: [] as unknown[],
    folder: [] as unknown[],
    downloads: [] as unknown[],
    list: 0,
    jobs: 0,
    youtube: 0,
  };
  let next = 0;
  server.use(
    http.get(`${ORIGIN}/api/yubal/settings`, () =>
      HttpResponse.json({ base_url: "http://yubal:8000", configured: true }),
    ),
    http.get(`${ORIGIN}/api/yubal/jobs`, () => {
      calls.jobs += 1;
      return HttpResponse.json({ jobs: [] });
    }),
    http.post(`${ORIGIN}/api/find/youtube-music`, () => {
      calls.youtube += 1;
      return HttpResponse.json({ songs: [], albums: [], library_checked: true });
    }),
    http.get(CONNECTION, () => {
      calls.connection += 1;
      const status = statuses[Math.min(next, statuses.length - 1)];
      next += 1;
      if (status === 409) {
        return HttpResponse.json({ detail: "slskd isn’t set up." }, { status: 409 });
      }
      return HttpResponse.json({ status });
    }),
    http.post(CONNECTION, () => {
      calls.connect += 1;
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(CONNECTION, () => {
      calls.disconnect += 1;
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(SEARCH, async ({ request }) => {
      calls.search.push(await request.json());
      if (held) await held;
      return HttpResponse.json({ people });
    }),
    http.post(FOLDER, async ({ request }) => {
      calls.folder.push(await request.json());
      return HttpResponse.json(folder ?? { path: XMAS, files: [] });
    }),
    http.post(DOWNLOADS, async ({ request }) => {
      calls.downloads.push(await request.json());
      return HttpResponse.json({ queued: 1, failed: 0 });
    }),
    http.get(DOWNLOADS, () => {
      const list = lists[Math.min(calls.list, lists.length - 1)];
      calls.list += 1;
      return HttpResponse.json(list);
    }),
  );
  return calls;
}

/** The address the router is at, and a Back button. */
function Address() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output aria-label="Address">{location.pathname + location.search}</output>
      <button type="button" onClick={() => void navigate(-1)}>
        Back
      </button>
    </>
  );
}

/** The page, a button that unmounts and remounts it under the same query
 * client and router, and the address. */
function Remountable() {
  const [shown, setShown] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setShown((was) => !was)}>
        Toggle page
      </button>
      {shown && <FindMusicPage />}
      <Address />
    </>
  );
}

/** A bare `invalidateQueries()`, as deleting an album or an artist does. */
function InvalidateEverything() {
  const qc = useQueryClient();
  return (
    <button type="button" onClick={() => void qc.invalidateQueries()}>
      Invalidate everything
    </button>
  );
}

/** Saving slskd's settings, as Settings → Sources does. */
function SaveSlskd() {
  const save = useSaveSlskdSettings();
  return (
    <button type="button" onClick={() => save.mutate({ base_url: "http://slskd:5030" })}>
      Save slskd
    </button>
  );
}

function renderPage(route = "/find?source=soulseek") {
  return renderWithProviders(<Remountable />, { route, path: "/find" });
}

/** Open the Soulseek side, connected, and search for `term`. */
async function searchFor(term: string) {
  renderPage();
  const user = userEvent.setup();
  await screen.findByText("Connected to Soulseek.");
  const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
  await user.clear(box);
  await user.type(box, term);
  await user.keyboard("{Enter}");
  return user;
}

function findPerson(username: string): Promise<HTMLElement> {
  return screen.findByRole("heading", { level: 2, name: username });
}

/** The names on the result cards, in order (the Downloads list has a level-2
 * heading of its own). */
function cardNames(): (string | null)[] {
  return screen
    .getAllByRole("heading", { level: 2 })
    .filter((heading) => heading.closest("[data-slot=card]") !== null)
    .map((heading) => heading.textContent);
}

function card(username: string): HTMLElement {
  const heading = screen.getByRole("heading", { level: 2, name: username });
  const found = heading.closest<HTMLElement>("[data-slot=card]");
  if (found === null) throw new Error(`no card for ${username}`);
  return found;
}

afterEach(() => {
  focusManager.setFocused(undefined);
});

describe("the source switch", () => {
  test("switching to Soulseek keeps the query and searches it once; switching back costs nothing", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderPage("/find?q=tino");
    await screen.findByText("0 results · YouTube Music");
    const source = screen.getByRole("group", { name: "Source" });

    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    expect(within(source).getByRole("button", { name: "Soulseek" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(await screen.findByText("1 person · Soulseek")).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search Soulseek" })).toHaveValue("tino");
    expect(calls.search).toEqual([{ q: "tino" }]);
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent(
      "/find?source=soulseek&q=tino",
    );
    // Each side has its own Downloads list: this one is slskd's.
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    expect(await within(downloads).findByText("No downloads yet.")).toBeInTheDocument();
    expect(calls.list).toBe(1);
    expect(calls.jobs).toBe(1);

    await user.click(within(source).getByRole("button", { name: "YouTube Music" }));
    await screen.findByText("0 results · YouTube Music");
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent("/find?q=tino");
    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    expect(await screen.findByText("1 person · Soulseek")).toBeInTheDocument();
    // Both answers came from the cache.
    expect(calls.search).toHaveLength(1);
    expect(calls.youtube).toBe(1);
  });

  test("switching with no query on screen searches nothing", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderPage("/find");
    await user.click(screen.getByRole("button", { name: "Soulseek" }));
    expect(await screen.findByText("Connected to Soulseek.")).toBeInTheDocument();
    expect(screen.getByText("Search Soulseek", { selector: "p" })).toBeInTheDocument();
    expect(calls.search).toHaveLength(0);
  });
});

describe("a Soulseek search is sent only by the owner", () => {
  test("not on refocus or remount: the answer comes from the cache", async () => {
    const calls = serve();
    const user = await searchFor("tino");
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(calls.search).toEqual([{ q: "tino" }]);

    // Refocus. The control: the connection IS read again on a refocus, so the
    // event reached the query client.
    const readsBefore = calls.connection;
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await waitFor(() => expect(calls.connection).toBeGreaterThan(readsBefore));
    expect(calls.search).toHaveLength(1);

    // Remount under the same client.
    await user.click(screen.getByRole("button", { name: "Toggle page" }));
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Toggle page" }));
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(calls.search).toHaveLength(1);
  });

  test("a reload waits for Search; Search sends it", async () => {
    const calls = serve();
    renderPage("/find?source=soulseek&q=tino");
    expect(await screen.findByText("Press Search to look for “tino”.")).toBeInTheDocument();
    expect(calls.search).toHaveLength(0);

    await userEvent.setup().click(screen.getByRole("button", { name: "Search" }));
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(calls.search).toEqual([{ q: "tino" }]);
  });

  test("a failed search is not retried by a refocus; Retry sends it again", async () => {
    const calls = serve();
    server.use(
      http.post(SEARCH, async ({ request }) => {
        calls.search.push(await request.json());
        return HttpResponse.json(
          { detail: "slskd is busy with another search. Try again in a moment." },
          { status: 502 },
        );
      }, { once: true }),
    );
    const user = await searchFor("tino");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("slskd is busy with another search. Try again in a moment.");

    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await waitFor(() => expect(calls.connection).toBeGreaterThan(1));
    expect(calls.search).toHaveLength(1);

    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(calls.search).toHaveLength(2);
  });

  test("a proxy's bodyless 502 reads as the fallback line", async () => {
    serve();
    server.use(http.post(SEARCH, () => new HttpResponse(null, { status: 502 })));
    await searchFor("tino");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn’t search Soulseek. Try again.",
    );
  });

  test("while it runs, one line says it is searching and how long it can take", async () => {
    const { held, release } = gate();
    serve({ held });
    await searchFor("tino");
    expect(await screen.findByText("Searching Soulseek, up to 20 seconds…")).toBeInTheDocument();
    release();
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(screen.queryByText("Searching Soulseek, up to 20 seconds…")).not.toBeInTheDocument();
  });

  test("the same query again is searched again, and its old answer stays meanwhile", async () => {
    const calls = serve();
    const user = await searchFor("tino");
    await findPerson("hongkongfooey");
    const second = gate();
    server.use(
      http.post(SEARCH, async ({ request }) => {
        calls.search.push(await request.json());
        await second.held;
        return HttpResponse.json({ people: [person("hongkongfooey")] });
      }),
    );
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(calls.search).toHaveLength(2));
    // Held: the old answer is on screen, and nothing visible was put above it
    // (the line is only said).
    expect(screen.getByRole("heading", { level: 2, name: "hongkongfooey" })).toBeInTheDocument();
    expect(screen.getByText("Searching Soulseek, up to 20 seconds…")).toHaveClass("sr-only");
    second.release();
    await waitFor(() =>
      expect(screen.queryByText("Searching Soulseek, up to 20 seconds…")).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("heading", { level: 2, name: "hongkongfooey" })).toBeInTheDocument();
  });

  test("the searching line's live region is there before the search starts", async () => {
    const { held, release } = gate();
    serve({ held });
    renderPage();
    const user = userEvent.setup();
    await screen.findByText("Connected to Soulseek.");
    // A region mounted together with its text is often not read.
    const before = new Set<Element>(document.querySelectorAll("output"));
    await user.type(screen.getByRole("searchbox", { name: "Search Soulseek" }), "tino{Enter}");
    const line = await screen.findByText("Searching Soulseek, up to 20 seconds…");
    expect(line.tagName).toBe("OUTPUT");
    expect(line).not.toHaveClass("sr-only");
    expect(before.has(line)).toBe(true);
    release();
    await findPerson("hongkongfooey");
  });

  test("Retry after a re-run failed sends the search again", async () => {
    const calls = serve();
    const user = await searchFor("tino");
    await findPerson("hongkongfooey");
    server.use(
      http.post(SEARCH, async ({ request }) => {
        calls.search.push(await request.json());
        return HttpResponse.json(
          { detail: "slskd is busy with another search. Try again in a moment." },
          { status: 502 },
        );
      }, { once: true }),
    );
    await user.click(screen.getByRole("button", { name: "Search" }));
    const alert = await screen.findByRole("alert");
    // The old answer is still on screen, so only a forced send can retry.
    expect(screen.getByRole("heading", { level: 2, name: "hongkongfooey" })).toBeInTheDocument();
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.search).toHaveLength(3));
  });

  test("a bare invalidation (deleting an album does one) does not make a cached search send again", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <Remountable />
        <InvalidateEverything />
      </>,
      { route: "/find?q=tino", path: "/find" },
    );
    await screen.findByText("0 results · YouTube Music");
    const source = screen.getByRole("group", { name: "Source" });
    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    await findPerson("hongkongfooey");
    await user.click(within(source).getByRole("button", { name: "YouTube Music" }));
    await screen.findByText("0 results · YouTube Music");
    await user.click(screen.getByRole("button", { name: "Invalidate everything" }));
    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    await pause(100);
    expect(calls.search).toHaveLength(1);
  });

  test("with the app's own client, whose default retries once, a failed search is sent once", async () => {
    const calls = serve();
    server.use(
      http.post(SEARCH, async ({ request }) => {
        calls.search.push(await request.json());
        return HttpResponse.json({ detail: "slskd is busy." }, { status: 502 });
      }),
    );
    render(
      <QueryClientProvider client={createAppQueryClient()}>
        <MemoryRouter initialEntries={["/find?source=soulseek"]}>
          <Routes>
            <Route path="/find" element={<FindMusicPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await screen.findByText("Connected to Soulseek.");
    await user.type(screen.getByRole("searchbox", { name: "Search Soulseek" }), "tino{Enter}");
    // Long enough for the app's retry (one second) to have happened.
    expect(await screen.findByText("slskd is busy.", undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(calls.search).toHaveLength(1);
  });
});

describe("the connection", () => {
  test("while disconnected, Search sends nothing and the line says why; Connect connects", async () => {
    const calls = serve({ statuses: ["disconnected", "connecting", "connected"] });
    const user = userEvent.setup();
    renderPage("/find?source=soulseek&q=tino");
    const line = await screen.findByText("Not connected to Soulseek. Connect to search.");
    const search = screen.getByRole("button", { name: "Search" });
    expect(search).toHaveAttribute("aria-disabled", "true");
    expect(search).toHaveAccessibleDescription("Not connected to Soulseek. Connect to search.");
    await user.click(search);
    expect(calls.search).toHaveLength(0);
    expect(line).toBeInTheDocument();

    const connect = screen.getByRole("button", { name: "Connect" });
    await user.click(connect);
    expect(calls.connect).toBe(1);
    // Read again after the press, then every second while connecting.
    expect(await screen.findByText("Connecting to Soulseek…")).toBeInTheDocument();
    expect(
      await screen.findByText("Connected to Soulseek.", undefined, { timeout: 3000 }),
    ).toBeInTheDocument();
    // One button throughout, so the focus stayed on it.
    expect(screen.getByRole("button", { name: "Disconnect" })).toBe(connect);
    expect(connect).toHaveFocus();
    // Connecting is not a search: the query on screen waits for Search.
    expect(calls.search).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Search" })).not.toHaveAttribute("aria-disabled");
  });

  test("switching to Soulseek while disconnected sends no search", async () => {
    const calls = serve({ statuses: ["disconnected"] });
    const user = userEvent.setup();
    renderPage("/find?q=tino");
    await user.click(await screen.findByRole("button", { name: "Soulseek" }));
    expect(
      await screen.findByText("Not connected to Soulseek. Connect to search."),
    ).toBeInTheDocument();
    expect(calls.connection).toBeGreaterThan(0);
    expect(calls.search).toHaveLength(0);
  });

  test("switching back to Soulseek, already known disconnected, sends no search", async () => {
    const calls = serve({ statuses: ["disconnected"] });
    const user = userEvent.setup();
    renderPage("/find?source=soulseek");
    await screen.findByText("Not connected to Soulseek. Connect to search.");
    const source = screen.getByRole("group", { name: "Source" });
    await user.click(within(source).getByRole("button", { name: "YouTube Music" }));
    await user.type(screen.getByRole("searchbox", { name: "Search YouTube Music" }), "tino{Enter}");
    await screen.findByText("0 results · YouTube Music");
    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    expect(
      await screen.findByText("Not connected to Soulseek. Connect to search."),
    ).toBeInTheDocument();
    // Search is blocked, so nothing invites a press of it.
    expect(screen.queryByText("Press Search to look for “tino”.")).not.toBeInTheDocument();
    expect(screen.getByText("Find music people share.")).toBeInTheDocument();
    expect(calls.search).toHaveLength(0);
  });

  test("a submit Search cannot send leaves the address alone", async () => {
    serve({ statuses: ["disconnected"] });
    const user = userEvent.setup();
    renderPage("/find?source=soulseek&q=tino");
    await screen.findByText("Not connected to Soulseek. Connect to search.");
    const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
    await user.clear(box);
    await user.type(box, "rossi{Enter}");
    // Emptying the box cleared the search; the blocked submit set nothing.
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent(
      /^\/find\?source=soulseek$/,
    );
    expect(box).toHaveValue("rossi");
  });

  test("Disconnect disconnects", async () => {
    const calls = serve({ statuses: ["connected", "disconnected"] });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Disconnect" }));
    expect(
      await screen.findByText("Not connected to Soulseek. Connect to search."),
    ).toBeInTheDocument();
    expect(calls.disconnect).toBe(1);
  });

  test("a key that may not connect shows the backend's line", async () => {
    serve({ statuses: ["disconnected"] });
    const line = "This API key can’t connect or disconnect. It needs slskd’s administrator role.";
    server.use(http.post(CONNECTION, () => HttpResponse.json({ detail: line }, { status: 502 })));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(line);
  });

  test("not set up: one line says where, and there is no Connect", async () => {
    const calls = serve({ statuses: [409] });
    renderPage("/find?source=soulseek&q=tino");
    const link = await screen.findByRole("link", { name: "Settings → Sources" });
    expect(link).toHaveAttribute("href", "/settings/sources");
    expect(link.closest("p")).toHaveTextContent("To search Soulseek, set up slskd in Settings → Sources.");
    expect(screen.queryByRole("button", { name: "Connect" })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Search" }));
    expect(calls.search).toHaveLength(0);
  });

  test("a connection that cannot be read is one line with Retry", async () => {
    serve();
    server.use(
      http.get(CONNECTION, () =>
        HttpResponse.json(
          { detail: "Couldn’t reach slskd. Check it’s running and its address in Settings." },
          { status: 502 },
        ),
      ),
    );
    renderPage();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Couldn’t reach slskd. Check it’s running and its address in Settings.",
    );
    expect(within(alert).getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  test("once connected, the connection is not read again on its own", async () => {
    const calls = serve({ statuses: ["disconnected", "connecting", "connected"] });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect" }));
    await screen.findByText("Connected to Soulseek.", undefined, { timeout: 3000 });
    const reads = calls.connection;
    await pause(CONNECTION_POLL_MS * 1.5);
    expect(calls.connection).toBe(reads);
  }, 10_000);

  test("a failed read while connecting stops the poll; the line's Retry is the way on", async () => {
    serve();
    let reads = 0;
    server.use(
      http.get(CONNECTION, () => {
        reads += 1;
        return reads === 1
          ? HttpResponse.json({ status: "connecting" })
          : HttpResponse.json({ detail: "Couldn’t reach slskd." }, { status: 502 });
      }),
    );
    renderPage();
    await screen.findByText("Couldn’t reach slskd.", undefined, { timeout: 3000 });
    const after = reads;
    await pause(CONNECTION_POLL_MS * 1.5);
    expect(reads).toBe(after);
  }, 10_000);

  test("a connection read that failed after \"connected\" blocks the switch's search too", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Connected to Soulseek.");
    server.use(
      http.get(CONNECTION, () =>
        HttpResponse.json({ detail: "Couldn’t reach slskd." }, { status: 502 }),
      ),
    );
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await screen.findByText("Couldn’t reach slskd.");
    const source = screen.getByRole("group", { name: "Source" });
    await user.click(within(source).getByRole("button", { name: "YouTube Music" }));
    await user.type(screen.getByRole("searchbox", { name: "Search YouTube Music" }), "tino{Enter}");
    await screen.findByText("0 results · YouTube Music");
    await user.click(within(source).getByRole("button", { name: "Soulseek" }));
    expect(await screen.findByText("Couldn’t reach slskd.")).toBeInTheDocument();
    await pause(100);
    expect(calls.search).toHaveLength(0);
  });

  test("while the connection is read, Search and the box name a line that is there, and nothing invites a press", async () => {
    serve();
    const { held, release } = gate();
    server.use(
      http.get(CONNECTION, async () => {
        await held;
        return HttpResponse.json({ status: "connected" });
      }),
    );
    renderPage("/find?source=soulseek&q=tino");
    const search = await screen.findByRole("button", { name: "Search" });
    expect(search).toHaveAttribute("aria-disabled", "true");
    expect(search).toHaveAccessibleDescription("Checking slskd…");
    expect(screen.getByRole("searchbox", { name: "Search Soulseek" })).toHaveAccessibleDescription(
      "Checking slskd…",
    );
    expect(screen.queryByText("Press Search to look for “tino”.")).not.toBeInTheDocument();
    release();
    expect(await screen.findByText("Press Search to look for “tino”.")).toBeInTheDocument();
  });

  test("while disconnected, the search box says why Enter does nothing", async () => {
    serve({ statuses: ["disconnected"] });
    renderPage();
    await screen.findByText("Not connected to Soulseek. Connect to search.");
    expect(screen.getByRole("searchbox", { name: "Search Soulseek" })).toHaveAccessibleDescription(
      "Not connected to Soulseek. Connect to search.",
    );
  });

  test("saving slskd's settings reads the connection again: the setup line does not outlive the setup", async () => {
    serve({ statuses: [409, "connected"] });
    server.use(http.put(`${ORIGIN}/api/slskd/settings`, () => HttpResponse.json({})));
    renderWithProviders(
      <>
        <Remountable />
        <SaveSlskd />
      </>,
      { route: "/find?source=soulseek", path: "/find" },
    );
    await screen.findByRole("link", { name: "Settings → Sources" });
    await userEvent.setup().click(screen.getByRole("button", { name: "Save slskd" }));
    expect(await screen.findByText("Connected to Soulseek.")).toBeInTheDocument();
  });

  test("a second Connect while the first runs sends nothing", async () => {
    const calls = serve({ statuses: ["disconnected"] });
    const { held, release } = gate();
    server.use(
      http.post(CONNECTION, async () => {
        calls.connect += 1;
        await held;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderPage();
    const connect = await screen.findByRole("button", { name: "Connect" });
    connect.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(connect).toHaveAttribute("aria-disabled", "true"));
    await user.keyboard("{Enter}");
    await pause(50);
    expect(calls.connect).toBe(1);
    release();
  });

  test("a refusal is not left under a state it no longer speaks for", async () => {
    serve({ statuses: ["disconnected", "disconnected", "connected"] });
    const line = "This API key can’t connect or disconnect. It needs slskd’s administrator role.";
    server.use(http.post(CONNECTION, () => HttpResponse.json({ detail: line }, { status: 403 })));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Connect" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(line);
    // slskd connects some other way; the page reads it on a refocus.
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    expect(await screen.findByText("Connected to Soulseek.")).toBeInTheDocument();
    expect(screen.queryByText(line)).not.toBeInTheDocument();
  });
});

describe("the results", () => {
  test("one card per person, each folder its own table, read as slskd shows them", async () => {
    serve({
      people: [
        person("Eliasazerty", {
          upload_speed: 13_260_000,
          folders: [
            {
              path: String.raw`music\Tino Rossi`,
              files: [
                file("01 Petit Papa Noël.flac", {
                  size: 8_600_000,
                  length: 187,
                  bit_rate: null,
                  bit_depth: 16,
                  sample_rate: 44_100,
                }),
                file("02 Marinella.mp3", { bit_rate: 245, is_variable_bit_rate: true }),
              ],
            },
            { path: XMAS, files: [file("Tino Rossi - Petit Papa Noël.mp3")] },
          ],
        }),
      ],
    });
    await searchFor("tino");
    const eli = card("Eliasazerty");
    expect(
      within(eli).getByText("Upload speed 13.3 MB/s · Free slot: yes · Queue 0", {
        normalizer: (text) => text.replaceAll(" ", " "),
      }),
    ).toBeInTheDocument();
    const tables = within(eli).getAllByRole("table");
    expect(tables).toHaveLength(2);
    const [rossi] = tables;
    if (rossi === undefined) throw new Error("no table");
    expect(rossi).toHaveAccessibleName(String.raw`music\Tino Rossi`);
    expect(within(rossi).getAllByRole("columnheader").map((th) => th.textContent)).toEqual([
      "",
      "File",
      "Size",
      "Attributes",
      "Length",
    ]);
    // A header cell has no padding above its word: top-aligned, the word sits
    // on the table's top edge (owner, 2026-12-29). Only body cells align top.
    for (const th of within(rossi).getAllByRole("columnheader")) {
      expect(th).toHaveClass("align-middle");
      expect(th).not.toHaveClass("align-top");
    }
    const flac = within(rossi).getByRole("row", { name: /01 Petit Papa Noël\.flac/ });
    // A body cell of those columns keeps to the name's first line.
    for (const words of ["16/44.1kHz", "8.6 MB", "3:07"]) {
      expect(within(flac).getByText(words).closest("td")).toHaveClass("align-top");
    }
    const mp3 = within(rossi).getByRole("row", { name: /02 Marinella\.mp3/ });
    expect(within(mp3).getByText("245 kbps, VBR")).toBeInTheDocument();
  });

  test("peer text sits in <bdi>, so it cannot reorder the page around it", async () => {
    const hostile = "‮evil‬";
    serve({
      people: [person(hostile, { folders: [{ path: hostile, files: [file(`${hostile}.mp3`)] }] })],
    });
    await searchFor("tino");
    const name = await findPerson(hostile);
    expect(within(name).getByText(hostile).tagName).toBe("BDI");
    expect(screen.getByRole("heading", { level: 3, name: hostile }).querySelector("bdi")).toHaveTextContent(hostile);
    expect(screen.getByText(`${hostile}.mp3`).tagName).toBe("BDI");
  });

  test("a folder's box ticks every file in it, and shows when only some are ticked", async () => {
    serve({
      people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3"), file("b.mp3")] }] })],
    });
    const user = await searchFor("tino");
    const folderBox = await screen.findByRole("checkbox", { name: `Every file in ${XMAS}` });
    await user.click(screen.getByRole("checkbox", { name: "a.mp3" }));
    expect(folderBox).toHaveAttribute("aria-checked", "mixed");
    await user.click(folderBox);
    expect(folderBox).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("checkbox", { name: "b.mp3" })).toHaveAttribute("aria-checked", "true");
    await user.click(folderBox);
    expect(screen.getByRole("checkbox", { name: "a.mp3" })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("checkbox", { name: "b.mp3" })).toHaveAttribute("aria-checked", "false");
  });

  test("Download sends one request for the person and says how many were queued", async () => {
    const calls = serve({
      people: [
        person("barkbork", {
          folders: [
            { path: XMAS, files: [file("a.mp3", { size: 1_000_000 }), file("b.mp3", { size: 2_000_000 })] },
            { path: "", files: [file("loose.mp3", { size: 500_000 })] },
          ],
        }),
      ],
    });
    server.use(
      http.post(DOWNLOADS, async ({ request }) => {
        calls.downloads.push(await request.json());
        return HttpResponse.json({ queued: 2, failed: 1 });
      }),
    );
    const user = await searchFor("tino");
    expect(screen.queryByRole("button", { name: "Download from barkbork" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("checkbox", { name: "b.mp3" }));
    await user.click(screen.getByRole("checkbox", { name: "Every file in No folder" }));
    await user.click(screen.getByRole("checkbox", { name: "a.mp3" }));
    const download = screen.getByRole("button", { name: "Download from barkbork" });
    expect(download).toHaveAccessibleDescription(`3 files${SEP}3.5 MB`);
    await user.click(download);
    expect(await screen.findByText("2 queued, 1 not queued.")).toBeInTheDocument();
    expect(calls.downloads).toEqual([
      {
        username: "barkbork",
        files: [
          { folder: XMAS, name: "a.mp3", size: 1_000_000 },
          { folder: XMAS, name: "b.mp3", size: 2_000_000 },
          { folder: "", name: "loose.mp3", size: 500_000 },
        ],
      },
    ]);
    expect(download).toHaveFocus();
    // A new choice clears the line that spoke for the last send.
    await user.click(screen.getByRole("checkbox", { name: "a.mp3" }));
    expect(screen.queryByText("2 queued, 1 not queued.")).not.toBeInTheDocument();
  });

  test("a download's failure is the backend's line", async () => {
    serve();
    server.use(
      http.post(DOWNLOADS, () =>
        HttpResponse.json({ detail: "That person is offline. Try again later." }, { status: 502 }),
      ),
    );
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }));
    await user.click(screen.getByRole("button", { name: "Download from hongkongfooey" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That person is offline. Try again later.",
    );
  });

  test("more files than one request takes is said, not sent", async () => {
    const many = Array.from({ length: 1001 }, (_, i) => file(`${i}.mp3`, { size: 1 }));
    const calls = serve({ people: [person("hoarder", { folders: [{ path: XMAS, files: many }] })] });
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: `Every file in ${XMAS}` }));
    const download = screen.getByRole("button", { name: "Download from hoarder" });
    expect(download).toHaveAttribute("aria-disabled", "true");
    expect(download).toHaveAccessibleDescription(
      `1,001 files${SEP}1.0 KB 1,000 files at most per download.`,
    );
    await user.click(download);
    expect(calls.downloads).toHaveLength(0);
    // One fewer is sent.
    await user.click(screen.getByRole("checkbox", { name: "0.mp3" }));
    expect(download).toHaveAccessibleDescription(`1,000 files${SEP}1.0 KB`);
    expect(download).not.toHaveAttribute("aria-disabled");
    await user.click(download);
    await waitFor(() => expect(calls.downloads).toHaveLength(1));
    // Drawing 1,001 rows is the work here, not a wait: about 1 s alone, 3 s in
    // the full coverage run, 10 s at worst measured there on a busy machine.
  }, 15_000);

  test("a folder read again lists its full contents and keeps ticks on files still there", async () => {
    const calls = serve({
      people: [
        person("hongkongfooey", {
          folders: [{ path: XMAS, files: [file("kept.mp3", { size: 1_000_000 }), file("gone.mp3", { size: 2_000_000 })] }],
        }),
      ],
      folder: {
        path: XMAS,
        files: [file("kept.mp3", { size: 1_000_000 }), file("new.mp3", { size: 4_000_000 })],
      },
    });
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "kept.mp3" }));
    await user.click(screen.getByRole("checkbox", { name: "gone.mp3" }));
    const download = screen.getByRole("button", { name: "Download from hongkongfooey" });
    expect(download).toHaveAccessibleDescription(`2 files${SEP}3.0 MB`);

    await user.click(screen.getByRole("button", { name: "Search for additional files in this folder" }));
    expect(await screen.findByRole("checkbox", { name: "new.mp3" })).toHaveAttribute(
      "aria-checked",
      "false",
    );
    expect(calls.folder).toEqual([{ username: "hongkongfooey", folder: XMAS }]);
    expect(screen.queryByRole("checkbox", { name: "gone.mp3" })).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "kept.mp3" })).toHaveAttribute("aria-checked", "true");
    // The file that left is neither counted nor sent.
    expect(download).toHaveAccessibleDescription(`1 file${SEP}1.0 MB`);
    // Two files read back as two, one of them new: judged by name, not count.
    expect(screen.getByText("1 more file.")).toHaveRole("status");
    expect(screen.queryByText("No other files in this folder.")).not.toBeInTheDocument();
  });

  test("a failed folder read is a quiet line under its table; the files and ticks stay, and the button is the retry", async () => {
    const NO_FOLDER = "Couldn’t get more files from this folder. Try again later.";
    const calls = serve({
      people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3"), file("b.mp3")] }] })],
    });
    server.use(
      http.post(FOLDER, async ({ request }) => {
        calls.folder.push(await request.json());
        return HttpResponse.json({ detail: NO_FOLDER }, { status: 502 });
      }),
    );
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "a.mp3" }));
    const read = screen.getByRole("button", { name: "Search for additional files in this folder" });
    await user.click(read);

    const line = await within(card("barkbork")).findByText(NO_FOLDER);
    // Muted and polite: a failed optional read is no alarm, and takes no focus.
    expect(line).toHaveRole("status");
    expect(line).toHaveClass("text-muted-foreground");
    expect(line).not.toHaveClass("text-destructive");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(read).toHaveFocus();
    // Under that folder's table.
    const table = screen.getByRole("table", { name: XMAS });
    expect(table.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "a.mp3" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("checkbox", { name: "b.mp3" })).toHaveAttribute("aria-checked", "false");

    // Pressing again is the retry, and its answer replaces the line.
    const { held, release } = gate();
    server.use(
      http.post(FOLDER, async ({ request }) => {
        calls.folder.push(await request.json());
        await held;
        return HttpResponse.json({ detail: NO_FOLDER }, { status: 502 });
      }),
    );
    await user.click(read);
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "true"));
    expect(screen.queryByText(NO_FOLDER)).not.toBeInTheDocument();
    // The same element, so the line holds its place and its answer is said.
    expect(screen.getByText("Looking for more files…")).toBe(line);
    // The failure's words hold its height while the read runs, outside the
    // status and unseen. jsdom lays nothing out: these are tripwires, and the
    // browser at 320 and 375 px is the oracle.
    const cell = line.parentElement;
    if (cell === null) throw new Error("no cell");
    expect(cell).toHaveAttribute("data-held", NO_FOLDER);
    expect(cell).toHaveClass(
      "grid",
      "after:invisible",
      "after:col-start-1",
      "after:row-start-1",
      "after:content-[attr(data-held)]",
    );
    expect(line).toHaveClass("col-start-1", "row-start-1");
    release();
    expect(await screen.findByText(NO_FOLDER)).toBe(line);
    // Let go with the answer, which sets its own height.
    expect(cell).not.toHaveAttribute("data-held");
    expect(calls.folder).toHaveLength(2);
    expect(screen.getByRole("checkbox", { name: "a.mp3" })).toHaveAttribute("aria-checked", "true");
  });

  test("a folder never read, or read for the first time, holds no space for a failure", async () => {
    const { held, release } = gate();
    serve({ people: [person("barkbork")] });
    server.use(
      http.post(FOLDER, async () => {
        await held;
        return HttpResponse.json({ path: XMAS, files: [] });
      }),
    );
    const user = await searchFor("tino");
    const read = await screen.findByRole("button", { name: "Search for additional files in this folder" });
    const line = within(card("barkbork")).getByRole("status");
    expect(line).toBeEmptyDOMElement();
    // Out of the flow, so the column's gap is not added for it either.
    expect(line.parentElement).toHaveClass("sr-only");

    await user.click(read);
    expect(await screen.findByText("Looking for more files…")).toBe(line);
    expect(line.parentElement).not.toHaveClass("sr-only");
    expect(line.parentElement).toHaveAttribute("data-held", "");
    release();
    expect(await screen.findByText("No other files in this folder.")).toBe(line);
  });

  test("a long folder path can break after each backslash, in a card and in Downloads, and reads as plain text", async () => {
    const path = String.raw`music\Progressive_Metal.FLAC\Opeth\Blackwater Park (2001)\CD 01`;
    serve({
      people: [person("barkbork", { folders: [{ path, files: [file("a.mp3")] }] })],
      lists: [
        {
          people: [{ username: "zed", folders: [{ path, files: [transfer("b.mp3", "downloading")] }] }],
          active: false,
        },
      ],
    });
    await searchFor("tino");
    const heading = await screen.findByRole("heading", { level: 3, name: path });
    const row = await screen.findByRole("button", { name: path });
    for (const place of [heading, row]) {
      expect(place.textContent).toBe(path);
      // Isolated as a stranger's text, a word longer than the line still splits.
      const name = place.querySelector("bdi");
      expect(name).toHaveClass("min-w-0", "wrap-anywhere");
      expect(name?.querySelectorAll("wbr")).toHaveLength(4);
      expect(name?.querySelector("wbr")?.previousSibling?.textContent).toBe("music\\");
    }
    expect(screen.getByRole("table", { name: path })).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: `${path} progress` })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: `Every file in ${path}` })).toBeInTheDocument();
  });

  test("a folder read a proxy answers with a bare 502 reads as the same quiet line", async () => {
    serve();
    server.use(http.post(FOLDER, () => new HttpResponse(null, { status: 502 })));
    const user = await searchFor("tino");
    await user.click(
      await screen.findByRole("button", { name: "Search for additional files in this folder" }),
    );
    expect(
      await screen.findByText("Couldn’t get more files from this folder. Try again later."),
    ).toHaveRole("status");
  });

  test("a read that found nothing the search had not listed says so; the line speaks for the last read only", async () => {
    const NOTHING = "No other files in this folder.";
    serve({
      people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3")] }] })],
      folder: { path: XMAS, files: [file("a.mp3")] },
    });
    const user = await searchFor("tino");
    const read = await screen.findByRole("button", { name: "Search for additional files in this folder" });
    expect(screen.queryByText(NOTHING)).not.toBeInTheDocument();
    await user.click(read);
    const line = await within(card("barkbork")).findByText(NOTHING);
    expect(line).toHaveRole("status");
    expect(line).toHaveClass("text-muted-foreground");
    expect(read).toHaveFocus();

    // Pressed again, the line says it is looking while the read runs (the
    // folder's data stays, so only the page changes it), and the same answer
    // is said again.
    const { held, release } = gate();
    server.use(
      http.post(FOLDER, async () => {
        await held;
        return HttpResponse.json({ path: XMAS, files: [file("a.mp3")] });
      }),
    );
    await user.click(read);
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "true"));
    expect(screen.queryByText(NOTHING)).not.toBeInTheDocument();
    expect(screen.getByText("Looking for more files…")).toBe(line);
    release();
    expect(await screen.findByText(NOTHING)).toBeInTheDocument();

    // A failed read after it: only the failure.
    server.use(
      http.post(FOLDER, () =>
        HttpResponse.json({ detail: "Couldn’t get more files from this folder. Try again later." }, { status: 502 }),
      ),
    );
    await user.click(read);
    await screen.findByText("Couldn’t get more files from this folder. Try again later.");
    expect(screen.queryByText(NOTHING)).not.toBeInTheDocument();

    // A read that found more: how many.
    server.use(
      http.post(FOLDER, () => HttpResponse.json({ path: XMAS, files: [file("a.mp3"), file("b.mp3")] })),
    );
    await user.click(read);
    await screen.findByRole("checkbox", { name: "b.mp3" });
    expect(screen.queryByText(NOTHING)).not.toBeInTheDocument();
    expect(screen.queryByText(/Couldn’t get more files/)).not.toBeInTheDocument();
    expect(await screen.findByText("1 more file.")).toBe(line);
  });

  test("a retry after a read that succeeded and then failed says it is looking, not the old failure", async () => {
    // A read with data keeps its error while it runs again; only one with no
    // data goes back to pending. This is the arm a first failed read never
    // reaches.
    const NO_FOLDER = "Couldn’t get more files from this folder. Try again later.";
    serve({
      people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3")] }] })],
      folder: { path: XMAS, files: [file("a.mp3"), file("b.mp3"), file("c.mp3")] },
    });
    const user = await searchFor("tino");
    const read = await screen.findByRole("button", { name: "Search for additional files in this folder" });
    await user.click(read);
    // More than one: the plural.
    const line = await screen.findByText("2 more files.");

    server.use(http.post(FOLDER, () => HttpResponse.json({ detail: NO_FOLDER }, { status: 502 })));
    await user.click(read);
    expect(await screen.findByText(NO_FOLDER)).toBe(line);
    // The failure keeps what the read found.
    expect(screen.getByRole("checkbox", { name: "c.mp3" })).toBeInTheDocument();

    const { held, release } = gate();
    server.use(
      http.post(FOLDER, async () => {
        await held;
        return HttpResponse.json({ path: XMAS, files: [file("a.mp3"), file("b.mp3"), file("c.mp3")] });
      }),
    );
    await user.click(read);
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "true"));
    expect(line).toHaveTextContent("Looking for more files…");
    expect(screen.queryByText(NO_FOLDER)).not.toBeInTheDocument();
    release();
    await waitFor(() => expect(line).toHaveTextContent("2 more files."));
  });

  test("a folder read belongs to its search: a later search listing the same folder starts clean", async () => {
    const NO_FOLDER = "Couldn’t get more files from this folder. Try again later.";
    // Both searches find the same person and folder; the second lists a file
    // the first did not.
    const listings: Record<string, string[]> = { tino: ["a.mp3"], rossi: ["a.mp3", "z-new.mp3"] };
    const calls = serve();
    server.use(
      http.post(SEARCH, async ({ request }) => {
        const body = (await request.json()) as { q: string };
        calls.search.push(body);
        const names = listings[body.q] ?? [];
        return HttpResponse.json({
          people: [person("barkbork", { folders: [{ path: XMAS, files: names.map((name) => file(name)) }] })],
        });
      }),
      http.post(FOLDER, async ({ request }) => {
        calls.folder.push(await request.json());
        return HttpResponse.json({ detail: NO_FOLDER }, { status: 502 });
      }, { once: true }),
    );
    const user = await searchFor("tino");
    await user.click(
      await screen.findByRole("button", { name: "Search for additional files in this folder" }),
    );
    await screen.findByText(NO_FOLDER);

    // The read fails no more, and finds only what the first search listed.
    server.use(
      http.post(FOLDER, async ({ request }) => {
        calls.folder.push(await request.json());
        return HttpResponse.json({ path: XMAS, files: [file("a.mp3")] });
      }),
    );
    const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
    await user.clear(box);
    await user.type(box, "rossi{Enter}");
    // The second search's files, and no line it did not earn.
    expect(await screen.findByRole("checkbox", { name: "z-new.mp3" })).toBeInTheDocument();
    expect(screen.queryByText(NO_FOLDER)).not.toBeInTheDocument();
    expect(screen.queryByText(/No other files|\d+ more files?\./)).not.toBeInTheDocument();

    // Read in this search, then the first search's read cannot hide its new file.
    await user.click(screen.getByRole("button", { name: "Search for additional files in this folder" }));
    expect(await screen.findByText("No other files in this folder.")).toBeInTheDocument();
    expect(calls.folder).toHaveLength(2);
    await user.clear(box);
    await user.type(box, "tino{Enter}");
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent("q=tino"),
    );
    // Back at the first search, its own read: the failure, sent once.
    expect(await screen.findByText(NO_FOLDER)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "z-new.mp3" })).not.toBeInTheDocument();
    expect(calls.folder).toHaveLength(2);
  });

  test("a folder that read a new file before the search found it shows the search's new file", async () => {
    // Reviewer's probe 2: the first search reads the folder and gets [a]; the
    // second lists it as [a, z-new].
    const listings: Record<string, string[]> = { tino: ["a.mp3"], rossi: ["a.mp3", "z-new.mp3"] };
    const calls = serve({ folder: { path: XMAS, files: [file("a.mp3")] } });
    server.use(
      http.post(SEARCH, async ({ request }) => {
        const body = (await request.json()) as { q: string };
        calls.search.push(body);
        return HttpResponse.json({
          people: [
            person("barkbork", {
              folders: [{ path: XMAS, files: (listings[body.q] ?? []).map((name) => file(name)) }],
            }),
          ],
        });
      }),
    );
    const user = await searchFor("tino");
    await user.click(
      await screen.findByRole("button", { name: "Search for additional files in this folder" }),
    );
    await screen.findByText("No other files in this folder.");
    const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
    await user.clear(box);
    await user.type(box, "rossi{Enter}");
    expect(await screen.findByRole("checkbox", { name: "z-new.mp3" })).toBeInTheDocument();
    expect(screen.queryByText("No other files in this folder.")).not.toBeInTheDocument();
    expect(calls.folder).toHaveLength(1);
  });

  test("within one search a read survives sorting, folding and Show more, and running it again", async () => {
    const calls = serve({
      people: [
        person("slow-short", { upload_speed: 1, queue_length: 0, folders: [{ path: XMAS, files: [file("a.mp3")] }] }),
        ...Array.from({ length: 5 }, (_, i) =>
          person(`fast${i}`, { upload_speed: 10_000 + i, queue_length: 5 }),
        ),
      ],
      folder: { path: XMAS, files: [file("a.mp3"), file("b.mp3")] },
    });
    const user = await searchFor("tino");
    await user.click(screen.getByRole("button", { name: "Queue" }));
    const slow = card("slow-short");
    await user.click(
      within(slow).getByRole("button", { name: "Search for additional files in this folder" }),
    );
    expect(await within(slow).findByText("1 more file.")).toBeInTheDocument();

    function shown() {
      const found = card("slow-short");
      expect(within(found).getByRole("checkbox", { name: "b.mp3" })).toBeInTheDocument();
      expect(within(found).getByText("1 more file.")).toBeInTheDocument();
    }
    // By speed it is sixth: off screen, then back with Show more.
    await user.click(screen.getByRole("button", { name: "Upload speed" }));
    expect(screen.queryByRole("heading", { level: 2, name: "slow-short" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more (1 left)" }));
    shown();
    // Folded and opened again.
    await user.click(screen.getByRole("switch", { name: "Fold results" }));
    await user.click(screen.getByRole("button", { name: "slow-short" }));
    shown();
    // The same search run again keeps it.
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(calls.search).toHaveLength(2));
    await waitFor(() =>
      expect(screen.queryByText("Searching Soulseek, up to 20 seconds…")).not.toBeInTheDocument(),
    );
    shown();
    expect(calls.folder).toHaveLength(1);
  });

  test("a file the search listed keeps the search's details when the folder's reply gives none", async () => {
    serve({
      people: [
        person("barkbork", {
          folders: [
            {
              path: XMAS,
              files: [
                file("a.mp3", { bit_rate: 320, length: 205 }),
                file("b.flac", { bit_rate: null, bit_depth: 16, sample_rate: 44_100, length: 187 }),
              ],
            },
          ],
        }),
      ],
      // Many peers answer a folder read with no attributes and no length.
      folder: {
        path: XMAS,
        files: [
          file("a.mp3", { bit_rate: null, is_variable_bit_rate: null, length: null }),
          file("b.flac", { bit_rate: null, bit_depth: 24, sample_rate: 96_000, length: 190 }),
          file("c.mp3", { bit_rate: null, is_variable_bit_rate: null, length: null }),
        ],
      },
    });
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "a.mp3" }));
    await user.click(screen.getByRole("button", { name: "Search for additional files in this folder" }));
    const table = screen.getByRole("table", { name: XMAS });
    const c = await within(table).findByRole("row", { name: /c\.mp3/ });

    const a = within(table).getByRole("row", { name: /a\.mp3/ });
    expect(within(a).getByText("320 kbps")).toBeInTheDocument();
    expect(within(a).getByText("3:25")).toBeInTheDocument();
    expect(within(a).getByRole("checkbox", { name: "a.mp3" })).toHaveAttribute("aria-checked", "true");
    // What the reply gives wins.
    const b = within(table).getByRole("row", { name: /b\.flac/ });
    expect(within(b).getByText("24/96kHz")).toBeInTheDocument();
    expect(within(b).getByText("3:10")).toBeInTheDocument();
    // A file only the read found shows what the reply gave: no attributes, no length.
    expect(within(c).queryByText(/kbps|kHz|\d:\d\d/)).not.toBeInTheDocument();
  });

  test("people with no free slot are hidden until the switch is turned off", async () => {
    serve({ people: [person("open"), person("full", { free_slot: false })] });
    const user = await searchFor("tino");
    await findPerson("open");
    expect(screen.getByText("2 people · Soulseek")).toBeInTheDocument();
    // The switch counts the people it can hide.
    const hide = screen.getByRole("switch", { name: "Hide people with no free slot (1)" });
    expect(hide).toBeChecked();
    expect(screen.queryByRole("heading", { level: 2, name: "full" })).not.toBeInTheDocument();
    await user.click(hide);
    expect(screen.getByRole("heading", { level: 2, name: "full" })).toBeInTheDocument();
  });

  test("everyone with no free slot: one line, and the switch to show them", async () => {
    serve({ people: [person("full", { free_slot: false })] });
    await searchFor("tino");
    expect(await screen.findByText("No one who answered has a free slot.")).toBeInTheDocument();
  });

  test("sort by queue puts the shortest queue first", async () => {
    serve({
      people: [
        person("fast-long", { upload_speed: 9_000_000, queue_length: 9 }),
        person("slow-short", { upload_speed: 1_000_000, queue_length: 1 }),
      ],
    });
    const user = await searchFor("tino");
    await findPerson("fast-long");
    expect(cardNames()).toEqual(["fast-long", "slow-short"]);
    await user.click(screen.getByRole("button", { name: "Queue" }));
    expect(cardNames()).toEqual(["slow-short", "fast-long"]);
  });

  test("fold shows only each card's header; a card's name opens it alone", async () => {
    serve({ people: [person("one"), person("two")] });
    const user = await searchFor("tino");
    await findPerson("one");
    expect(screen.getAllByRole("table")).toHaveLength(2);
    await user.click(screen.getByRole("switch", { name: "Fold results" }));
    expect(screen.queryAllByRole("table")).toHaveLength(0);
    const one = screen.getByRole("button", { name: "one" });
    expect(one).toHaveAttribute("aria-expanded", "false");
    await user.click(one);
    expect(one).toHaveAttribute("aria-expanded", "true");
    expect(within(card("one")).getByRole("table")).toBeInTheDocument();
    expect(within(card("two")).queryByRole("table")).not.toBeInTheDocument();
  });

  test("five cards, then Show more; focus moves to the first new card, and Tab goes on through them", async () => {
    serve({ people: Array.from({ length: 12 }, (_, i) => person(`p${i}`)) });
    const user = await searchFor("tino");
    await findPerson("p0");
    expect(cardNames()).toHaveLength(5);
    screen.getByRole("button", { name: "Show more (7 left)" }).focus();
    await user.keyboard("{Enter}");
    expect(cardNames()).toHaveLength(10);
    // On the first card the press added, not left on a button below them.
    expect(screen.getByRole("button", { name: "p5" })).toHaveFocus();
    await user.tab();
    expect(within(card("p5")).getByRole("checkbox", { name: `Every file in ${XMAS}` })).toHaveFocus();

    // The last press: focus on its first card, and the button is gone rather
    // than left dimmed.
    await user.click(screen.getByRole("button", { name: "Show more (2 left)" }));
    expect(cardNames()).toHaveLength(12);
    expect(screen.getByRole("button", { name: "p10" })).toHaveFocus();
    expect(screen.queryByRole("button", { name: /Show more/ })).not.toBeInTheDocument();
  });

  test("ticks survive the card leaving the screen", async () => {
    serve({
      people: [
        person("slow-short", { upload_speed: 1, queue_length: 0 }),
        ...Array.from({ length: 5 }, (_, i) =>
          person(`fast${i}`, { upload_speed: 10_000 + i, queue_length: 5 }),
        ),
      ],
    });
    const user = await searchFor("tino");
    await user.click(screen.getByRole("button", { name: "Queue" }));
    const slow = card("slow-short");
    await user.click(within(slow).getByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }));
    // By speed it is sixth: off screen.
    await user.click(screen.getByRole("button", { name: "Upload speed" }));
    expect(screen.queryByRole("heading", { level: 2, name: "slow-short" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Queue" }));
    expect(
      within(card("slow-short")).getByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }),
    ).toHaveAttribute("aria-checked", "true");
  });

  test("each query has its own ticks, Back to a cached one included", async () => {
    const calls = serve();
    const user = await searchFor("tino");
    const name = "Tino Rossi - Petit Papa Noël.mp3";
    await screen.findByRole("checkbox", { name });
    const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
    await user.clear(box);
    await user.type(box, "rossi{Enter}");
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent("q=rossi"),
    );
    await user.click(await screen.findByRole("checkbox", { name }));
    // Back to "tino": its answer is cached, so the list is on screen at once.
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent("q=tino");
    expect(screen.getByRole("checkbox", { name })).toHaveAttribute("aria-checked", "false");
    expect(calls.search).toEqual([{ q: "tino" }, { q: "rossi" }]);
  });

  test("nothing found", async () => {
    serve({ people: [] });
    await searchFor("zzzz");
    expect(await screen.findByText("No results for “zzzz”")).toBeInTheDocument();
    expect(screen.getByText("0 people · Soulseek")).toBeInTheDocument();
  });

  test("a file's name ticks its box", async () => {
    serve({ people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3")] }] })] });
    const user = await searchFor("tino");
    await user.click(await screen.findByText("a.mp3"));
    expect(screen.getByRole("checkbox", { name: "a.mp3" })).toHaveAttribute("aria-checked", "true");
  });

  test("each folder's read button says which folder, and no folder is a landmark", async () => {
    serve({
      people: [
        person("barkbork", {
          folders: [
            { path: XMAS, files: [file("a.mp3")] },
            { path: String.raw`music\Other`, files: [file("b.mp3")] },
          ],
        }),
      ],
    });
    await searchFor("tino");
    await findPerson("barkbork");
    const reads = screen.getAllByRole("button", { name: "Search for additional files in this folder" });
    expect(reads).toHaveLength(2);
    expect(reads[0]).toHaveAccessibleDescription(XMAS);
    expect(reads[1]).toHaveAccessibleDescription(String.raw`music\Other`);
    expect(screen.queryByRole("region", { name: XMAS })).not.toBeInTheDocument();
  });

  test("the files outside any folder offer no folder read: slskd cannot list an empty folder", async () => {
    serve({
      people: [person("barkbork", { folders: [{ path: "", files: [file("loose.mp3")] }] })],
    });
    await searchFor("tino");
    await screen.findByRole("checkbox", { name: "loose.mp3" });
    expect(
      screen.queryByRole("button", { name: "Search for additional files in this folder" }),
    ).not.toBeInTheDocument();
  });

  test("a second press while a folder is read again sends nothing", async () => {
    // The first read joins itself (TanStack dedupes a fetch with no data yet);
    // a read AGAIN would be cancelled and re-sent by a second refetch, which
    // is what the guard stops.
    const calls = serve();
    const user = await searchFor("tino");
    const read = await screen.findByRole("button", {
      name: "Search for additional files in this folder",
    });
    await user.click(read);
    await waitFor(() => expect(calls.folder).toHaveLength(1));
    await waitFor(() => expect(read).not.toHaveAttribute("aria-disabled"));
    const { held, release } = gate();
    server.use(
      http.post(FOLDER, async ({ request }) => {
        calls.folder.push(await request.json());
        await held;
        return HttpResponse.json({ path: XMAS, files: [] });
      }),
    );
    read.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(read).toHaveAttribute("aria-disabled", "true"));
    await user.keyboard("{Enter}");
    await pause(50);
    expect(calls.folder).toHaveLength(2);
    release();
  });

  test("a second press while a download is sent sends nothing", async () => {
    const calls = serve();
    const { held, release } = gate();
    server.use(
      http.post(DOWNLOADS, async ({ request }) => {
        calls.downloads.push(await request.json());
        await held;
        return HttpResponse.json({ queued: 1, failed: 0 });
      }),
    );
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }));
    const download = screen.getByRole("button", { name: "Download from hongkongfooey" });
    download.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(download).toHaveAttribute("aria-disabled", "true"));
    await user.keyboard("{Enter}");
    await pause(50);
    expect(calls.downloads).toHaveLength(1);
    release();
    await screen.findByText("1 queued.");
  });

  test("a sent Download stays inert until the ticks change", async () => {
    const calls = serve({
      people: [person("barkbork", { folders: [{ path: XMAS, files: [file("a.mp3"), file("b.mp3")] }] })],
    });
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: "a.mp3" }));
    const download = screen.getByRole("button", { name: "Download from barkbork" });
    await user.click(download);
    expect(await screen.findByText("1 queued.")).toBeInTheDocument();
    expect(download).toHaveAttribute("aria-disabled", "true");
    download.focus();
    await user.keyboard("{Enter}");
    expect(calls.downloads).toHaveLength(1);
    // A new choice re-arms it.
    await user.click(screen.getByRole("checkbox", { name: "b.mp3" }));
    expect(download).not.toHaveAttribute("aria-disabled");
  });
});

describe("the Soulseek Downloads list", () => {
  const ALBUM_A = String.raw`share\Artist\Album A`;
  const ALBUM_B = String.raw`music\Album B`;

  async function downloadsRegion(): Promise<HTMLElement> {
    return screen.findByRole("region", { name: "Downloads" });
  }

  /** Wait for a folder's status region to read `text` ("Album A: Queued"). */
  async function findStatus(region: HTMLElement, text: string, timeout = 1000) {
    await waitFor(
      () =>
        expect(within(region).getAllByRole("status").map((status) => status.textContent)).toContain(
          text,
        ),
      { timeout },
    );
  }

  test("slskd's downloads per person, unfinished first; each folder one line until opened", async () => {
    serve({
      lists: [
        {
          people: [
            {
              username: "zed",
              folders: [{ path: ALBUM_B, files: [transfer("01.flac", "done"), transfer("02.flac", "done")] }],
            },
            {
              username: "amy",
              folders: [
                {
                  path: ALBUM_A,
                  files: [
                    transfer("01.mp3", "downloading", { percent: 42.4, speed: 1_234_000 }),
                    transfer("02.mp3", "queued"),
                    transfer("03.mp3", "queued"),
                  ],
                },
              ],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    await within(downloads).findByRole("heading", { level: 3, name: "zed" });
    expect(
      within(downloads)
        .getAllByRole("heading", { level: 3 })
        .map((heading) => heading.textContent),
    ).toEqual(["amy", "zed"]);

    // A folder is named by the peer's full path, as slskd's page and the
    // result cards name it, and closed.
    const albumB = within(downloads).getByRole("button", { name: ALBUM_B });
    expect(albumB).toHaveAttribute("aria-expanded", "false");
    expect(within(downloads).queryByText("01.flac")).not.toBeInTheDocument();
    const rowB = albumB.closest("li");
    if (rowB === null) throw new Error("no row");
    expect(rowB).toHaveTextContent(`Done · 2 files`);
    expect(within(rowB).getByRole("status")).toHaveTextContent(`${ALBUM_B}: Done`);
    expect(within(rowB).queryByRole("progressbar")).not.toBeInTheDocument();

    // One file at a time from a peer: the rest queued is normal.
    const albumA = within(downloads).getByRole("button", { name: ALBUM_A });
    const rowA = albumA.closest("li");
    if (rowA === null) throw new Error("no row");
    expect(rowA).toHaveTextContent(`Downloading · 0 of 3 done`);
    expect(within(rowA).getByRole("progressbar", { name: `${ALBUM_A} progress` })).toHaveAttribute(
      "aria-valuenow",
      "14",
    );
    expect(rowA).toHaveTextContent("1.2 MB/s");

    await userEvent.setup().click(albumA);
    expect(albumA).toHaveAttribute("aria-expanded", "true");
    // The file's own speed would repeat the folder's beside the bar.
    expect(within(rowA).getByText("01.mp3").parentElement).toHaveTextContent(
      /^01\.mp3Downloading · 42%$/,
    );
    expect(within(rowA).getByText("02.mp3").parentElement).toHaveTextContent("02.mp3Queued");
  });

  /** A folder of one finished file, ended at `minute` past ten. */
  function ended(path: string, minute: number, state: Transfer["state"] = "done") {
    const ended_at = `2026-12-15T10:${String(minute).padStart(2, "0")}:00.5Z`;
    return { path, files: [transfer(`${path}.mp3`, state, { ended_at })] };
  }

  /** The list as it reads down the page: each person's name, then their folders. */
  function rows(region: HTMLElement): (string | null)[] {
    return Array.from(region.querySelectorAll("h3, button[aria-expanded]")).map(
      (row) => row.textContent,
    );
  }

  test("five finished folders, then Show more; focus moves to the first folder it adds", async () => {
    serve({
      lists: [
        {
          people: [
            // Oldest of all, so no folder of hers shows, and no name.
            { username: "old", folders: [ended("o1", 1), ended("o2", 2)] },
            {
              username: "amy",
              folders: [
                ended("a1", 3),
                ended("a2", 4),
                ended("a3", 5),
                { path: "a4", files: [transfer("a4.mp3", "queued")] },
              ],
            },
            {
              username: "zed",
              folders: [
                // Failed: always shown, and not one of the five.
                ended("z0", 0, "failed"),
                ...[6, 7, 8, 9, 10].map((minute) => ended(`z${minute}`, minute)),
              ],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    const more = await within(downloads).findByRole("button", { name: "Show more (5 left)" });
    expect(rows(downloads)).toEqual(["amy", "a4", "zed", "z10", "z9", "z8", "z7", "z6", "z0"]);

    more.focus();
    const user = userEvent.setup();
    await user.keyboard("{Enter}");
    expect(rows(downloads)).toEqual([
      "amy", "a4", "a3", "a2", "a1",
      "zed", "z10", "z9", "z8", "z7", "z6", "z0",
      "old", "o2", "o1",
    ]);
    // The first new row, which is above folders already on screen.
    expect(within(downloads).getByRole("button", { name: "a3" })).toHaveFocus();
    expect(within(downloads).queryByRole("button", { name: /Show more/ })).not.toBeInTheDocument();
  });

  test("a folder that finishes stays on screen, an opened one stays open, and no other row's words change", async () => {
    const finished = [1, 2, 3, 4, 5, 6].map((minute) => ended(`a${minute}`, minute));
    serve({
      lists: [
        {
          people: [
            { username: "amy", folders: finished },
            { username: "bob", folders: [{ path: "b1", files: [transfer("b1.mp3", "downloading")] }] },
          ],
          active: true,
        },
        {
          people: [
            // One more queued from amy, and cat arrives: amy's block goes
            // above bob's, whose folder has finished.
            {
              username: "amy",
              folders: [...finished, { path: "a9", files: [transfer("a9.mp3", "queued")] }],
            },
            { username: "bob", folders: [ended("b1", 30)] },
            { username: "cat", folders: [{ path: "c1", files: [transfer("c1.mp3", "queued")] }] },
          ],
          active: true,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    const oldest = await within(downloads).findByRole("button", { name: "a2" });
    expect(rows(downloads)).toEqual(["bob", "b1", "amy", "a6", "a5", "a4", "a3", "a2"]);
    await userEvent.setup().click(oldest);

    // Each row's live region, and what changes inside it.
    const said: (string | null | undefined)[] = [];
    const observer = new MutationObserver((records) => {
      for (const { target } of records) {
        const element = target instanceof Element ? target : target.parentElement;
        said.push(element?.closest("output")?.textContent);
      }
    });
    const regions = within(downloads).getAllByRole("status");
    for (const region of regions) {
      observer.observe(region, { childList: true, characterData: true, subtree: true });
    }

    // b1 took a place among the five; a2 was the one pushed out, but it is
    // open, so it stays, as the same row.
    await findStatus(downloads, "b1: Done", DOWNLOADS_POLL_MS + 1000);
    expect(rows(downloads)).toEqual([
      "amy", "a9", "a6", "a5", "a4", "a3", "a2",
      "cat", "c1",
      "bob", "b1",
    ]);
    // Named apart from the results' own "Show more", which can read the same.
    expect(
      within(downloads).getByRole("button", { name: "Show more (1 left)" }),
    ).toHaveAccessibleDescription("Downloads");
    expect(oldest).toBeInTheDocument();
    expect(oldest).toHaveAttribute("aria-expanded", "true");
    expect(oldest).toHaveFocus();
    expect(within(downloads).getByText("a2.mp3")).toBeInTheDocument();

    await act(async () => {});
    observer.disconnect();
    expect(new Set(said)).toEqual(new Set(["b1: Done"]));
    // The same elements, moved: none was taken down and built again.
    for (const region of regions) expect(region).toBeInTheDocument();
  }, 15_000);

  test("a failed read and Retry keep how many are shown and which folders are open", async () => {
    const list = {
      people: [
        {
          username: "amy",
          folders: [
            ...[1, 2, 3, 4, 5, 6].map((minute) => ended(`a${minute}`, minute)),
            { path: "a7", files: [transfer("a7.mp3", "queued")] },
          ],
        },
      ],
      active: true,
    };
    serve();
    let reads = 0;
    server.use(
      http.get(DOWNLOADS, () => {
        reads += 1;
        return reads === 2 ? new HttpResponse(null, { status: 502 }) : HttpResponse.json(list);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    const downloads = await downloadsRegion();
    await user.click(await within(downloads).findByRole("button", { name: "Show more (1 left)" }));
    await user.click(within(downloads).getByRole("button", { name: "a1" }));
    const alert = await within(downloads).findByRole("alert", undefined, {
      timeout: DOWNLOADS_POLL_MS + 1000,
    });
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await within(downloads).findByRole("button", { name: "a1" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(within(downloads).queryByRole("button", { name: /Show more/ })).not.toBeInTheDocument();
  }, 15_000);

  test("a folder that finished with failures reads Done with how many arrived, and keeps only what did not", async () => {
    serve({
      lists: [
        {
          people: [
            {
              username: "zed",
              folders: [
                {
                  path: ALBUM_B,
                  files: [
                    transfer("01.flac", "done"),
                    transfer("02.flac", "failed"),
                    transfer("03.flac", "cancelled"),
                  ],
                },
              ],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    const row = (await within(downloads).findByRole("button", { name: ALBUM_B })).closest("li");
    if (row === null) throw new Error("no row");
    expect(row).toHaveTextContent(`Done · 1 of 3 · 1 failed · 1 cancelled`);
    expect(within(row).getByRole("status")).toHaveTextContent(`${ALBUM_B}: Done`);
    await userEvent.setup().click(within(row).getByRole("button", { name: ALBUM_B }));
    // The file that arrived has no line: a finished download keeps only its
    // failures (owner, 2026-12-12, on the YouTube Music list).
    expect(within(row).getByText("01.flac").parentElement).toHaveTextContent(/^01\.flac$/);
    expect(within(row).getByText("02.flac").parentElement).toHaveTextContent("02.flacFailed");
    expect(within(row).getByText("03.flac").parentElement).toHaveTextContent("03.flacCancelled");
  });

  test("peer text sits in <bdi>", async () => {
    const hostile = "‮evil‬";
    serve({
      lists: [
        {
          people: [
            {
              username: hostile,
              folders: [{ path: hostile, files: [transfer(`${hostile}.mp3`, "done")] }],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    const heading = await within(downloads).findByRole("heading", { level: 3, name: hostile });
    expect(within(heading).getByText(hostile).tagName).toBe("BDI");
    const folder = within(downloads).getByRole("button", { name: hostile });
    expect(within(folder).getByText(hostile).tagName).toBe("BDI");
    await userEvent.setup().click(folder);
    expect(within(downloads).getByText(`${hostile}.mp3`).tagName).toBe("BDI");
  });

  test("read again while a file is queued or downloading, and not once none is", async () => {
    const queued = {
      people: [{ username: "amy", folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "queued")] }] }],
      active: true,
    };
    const done = {
      people: [{ username: "amy", folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "done")] }] }],
      active: false,
    };
    const calls = serve({ lists: [queued, done] });
    renderPage();
    const downloads = await downloadsRegion();
    await findStatus(downloads, `${ALBUM_A}: Queued`);
    await findStatus(downloads, `${ALBUM_A}: Done`, DOWNLOADS_POLL_MS + 1000);
    const reads = calls.list;
    await pause(DOWNLOADS_POLL_MS * 1.5);
    expect(calls.list).toBe(reads);
  }, 15_000);

  test("a failed read is one line with Retry, and the list is not read again on its own", async () => {
    const active = {
      people: [{ username: "amy", folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "queued")] }] }],
      active: true,
    };
    serve();
    let reads = 0;
    server.use(
      http.get(DOWNLOADS, () => {
        reads += 1;
        // A proxy's 502 with no body: the page's own line.
        return reads === 2 ? new HttpResponse(null, { status: 502 }) : HttpResponse.json(active);
      }),
    );
    renderPage();
    const downloads = await downloadsRegion();
    const alert = await within(downloads).findByRole("alert", undefined, {
      timeout: DOWNLOADS_POLL_MS + 1000,
    });
    expect(alert).toHaveTextContent("Couldn’t load downloads.");
    const after = reads;
    await pause(DOWNLOADS_POLL_MS * 1.5);
    expect(reads).toBe(after);
    await userEvent.setup().click(within(alert).getByRole("button", { name: "Retry" }));
    await findStatus(downloads, `${ALBUM_A}: Queued`);
  }, 15_000);

  test("a Download that queues a file reads the list again, so the files appear", async () => {
    const calls = serve({
      lists: [
        { people: [], active: false },
        {
          people: [
            {
              username: "hongkongfooey",
              folders: [{ path: XMAS, files: [transfer("Tino Rossi - Petit Papa Noël.mp3", "queued")] }],
            },
          ],
          active: false,
        },
      ],
    });
    const user = await searchFor("tino");
    const downloads = await downloadsRegion();
    await within(downloads).findByText("No downloads yet.");
    await user.click(await screen.findByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }));
    await user.click(screen.getByRole("button", { name: "Download from hongkongfooey" }));
    await findStatus(downloads, `${XMAS}: Queued`);
    expect(calls.list).toBe(2);
  });

  test("a Download slskd queued nothing of does not read the list again", async () => {
    const calls = serve();
    server.use(http.post(DOWNLOADS, () => HttpResponse.json({ queued: 0, failed: 1 })));
    const user = await searchFor("tino");
    const downloads = await downloadsRegion();
    await within(downloads).findByText("No downloads yet.");
    await user.click(await screen.findByRole("checkbox", { name: "Tino Rossi - Petit Papa Noël.mp3" }));
    await user.click(screen.getByRole("button", { name: "Download from hongkongfooey" }));
    await screen.findByText("0 queued, 1 not queued.");
    await pause(100);
    expect(calls.list).toBe(1);
  });

  test("between two files the folder still reads Downloading, with its bar", async () => {
    // A peer sends one file at a time: the first has arrived and the next
    // still reads queued, the moment a 2 s read can land in.
    serve({
      lists: [
        {
          people: [
            {
              username: "amy",
              folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "done"), transfer("02.mp3", "queued")] }],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    await findStatus(downloads, `${ALBUM_A}: Downloading`);
    expect(within(downloads).getByRole("progressbar", { name: `${ALBUM_A} progress` })).toBeInTheDocument();
  });

  test("a folder whose only started files were refused reads Queued, with no bar and no speed", async () => {
    // The person refused two files when they were queued; the rest wait in
    // their queue, and nothing is on its way.
    serve({
      lists: [
        {
          people: [
            {
              username: "amy",
              folders: [
                {
                  path: ALBUM_A,
                  files: [
                    transfer("01.mp3", "failed"),
                    transfer("02.mp3", "cancelled"),
                    transfer("03.mp3", "queued"),
                  ],
                },
              ],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    await findStatus(downloads, `${ALBUM_A}: Queued`);
    expect(within(downloads).queryByRole("progressbar")).not.toBeInTheDocument();
    expect(within(downloads).queryByText(/B\/s/)).not.toBeInTheDocument();
  });

  test("at xl, the label takes the Sort row's height only while the results open with it", async () => {
    // Beside the Sort row the label is centred in its 34 px; beside anything
    // else (the prompt, searching, nothing found, a failure) it keeps its own
    // line, level with that first line as on the YouTube Music side.
    const calls = serve();
    renderPage();
    const user = userEvent.setup();
    const label = await screen.findByRole("heading", { level: 2, name: "Downloads" });
    const line = label.parentElement;
    expect(line).not.toHaveClass("xl:min-h-8.5");

    const box = screen.getByRole("searchbox", { name: "Search Soulseek" });
    await screen.findByText("Connected to Soulseek.");
    await user.type(box, "tino{Enter}");
    await findPerson("hongkongfooey");
    expect(screen.getByRole("group", { name: "Sort by" })).toBeInTheDocument();
    expect(line).toHaveClass("xl:min-h-8.5");

    // A re-run that fails puts its line above the old answer: no longer level
    // with the Sort row.
    server.use(
      http.post(SEARCH, async ({ request }) => {
        calls.search.push(await request.json());
        return HttpResponse.json({ detail: "slskd is busy with another search." }, { status: 502 });
      }, { once: true }),
    );
    await user.click(screen.getByRole("button", { name: "Search" }));
    await screen.findByRole("alert");
    expect(line).not.toHaveClass("xl:min-h-8.5");

    // Nothing found.
    server.use(http.post(SEARCH, () => HttpResponse.json({ people: [] })));
    await user.clear(box);
    await user.type(box, "zzzz{Enter}");
    await screen.findByText("No results for “zzzz”");
    expect(line).not.toHaveClass("xl:min-h-8.5");
  });

  test("an opened folder lists its files by name, as the result table does", async () => {
    serve({
      lists: [
        {
          people: [
            {
              username: "amy",
              folders: [
                {
                  path: ALBUM_A,
                  files: [
                    transfer("10 - c.mp3", "queued"),
                    transfer("2 - b.mp3", "queued"),
                    transfer("1 - a.mp3", "downloading"),
                  ],
                },
              ],
            },
          ],
          active: false,
        },
      ],
    });
    renderPage();
    const downloads = await downloadsRegion();
    const folder = await within(downloads).findByRole("button", { name: ALBUM_A });
    await userEvent.setup().click(folder);
    const files = document.getElementById(folder.getAttribute("aria-controls") ?? "");
    if (files === null) throw new Error("no file list");
    const names = within(files)
      .getAllByRole("listitem")
      .map((item) => item.querySelector("bdi")?.textContent);
    expect(names).toEqual(["1 - a.mp3", "2 - b.mp3", "10 - c.mp3"]);
  });

  test.each(["disconnected", "connecting"] as const)(
    "shown while slskd is set up but %s: slskd keeps its list",
    async (status) => {
      const calls = serve({
        statuses: [status],
        lists: [
          {
            people: [{ username: "amy", folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "done")] }] }],
            active: false,
          },
        ],
      });
      renderPage();
      const downloads = await downloadsRegion();
      await findStatus(downloads, `${ALBUM_A}: Done`);
      expect(calls.list).toBeGreaterThan(0);
    },
  );

  test("a failed re-read of the connection keeps the list, and the folders open in it", async () => {
    const calls = serve({
      lists: [
        {
          people: [{ username: "amy", folders: [{ path: ALBUM_A, files: [transfer("01.mp3", "failed")] }] }],
          active: false,
        },
      ],
    });
    const user = userEvent.setup();
    const { unmount } = renderPage();
    await screen.findByText("Connected to Soulseek.");
    const folder = await within(await downloadsRegion()).findByRole("button", { name: ALBUM_A });
    await user.click(folder);
    expect(folder).toHaveAttribute("aria-expanded", "true");
    server.use(
      http.get(CONNECTION, () =>
        HttpResponse.json({ detail: "Couldn’t reach slskd." }, { status: 502 }),
      ),
    );
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await screen.findByText("Couldn’t reach slskd.");
    // The refocus reads the list again too: let that read land here, not in
    // the next test's handlers.
    await waitFor(() => expect(calls.list).toBe(2));
    // The same element, still open: the column was not taken down and rebuilt.
    expect(folder).toBeInTheDocument();
    expect(folder).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: "Downloads" })).toContainElement(folder);
    // Unmounted here, before `afterEach` hands focus back: that is one more
    // focus change, and with the list still mounted its read would land in
    // the next test's handlers.
    unmount();
  });

  test("not set up: no Downloads list, and nothing asks slskd for it", async () => {
    const calls = serve({ statuses: [409] });
    renderPage();
    await screen.findByRole("link", { name: "Settings → Sources" });
    expect(screen.queryByRole("region", { name: "Downloads" })).not.toBeInTheDocument();
    expect(calls.list).toBe(0);
  });

  test("the YouTube Music side never asks slskd for its list", async () => {
    const calls = serve();
    renderPage("/find");
    await screen.findByRole("region", { name: "Downloads" });
    await waitFor(() => expect(calls.jobs).toBe(1));
    expect(calls.list).toBe(0);
  });
});
