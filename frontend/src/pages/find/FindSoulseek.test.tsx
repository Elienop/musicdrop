import { focusManager } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { afterEach, describe, expect, test } from "vitest";

import type { components } from "@/api/schema";
import { SEGMENT_SEP as SEP } from "@/lib/format";
import { FindMusicPage } from "@/pages/find/FindMusicPage";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

type Person = components["schemas"]["SoulseekPerson"];
type File = components["schemas"]["SoulseekFile"];
type Folder = components["schemas"]["SoulseekFolder"];
type Status = components["schemas"]["SoulseekConnection"]["status"];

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

/** A handler that holds its answer until `release()` is called. */
function gate() {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { held, release };
}

/** slskd set up and connected (or `statuses` in turn, the last one kept), and
 * a search answering `people`. Each handler counts what it was sent. */
function serve({
  statuses = ["connected"] as (Status | 409)[],
  people = [person("hongkongfooey")],
  folder,
  held,
}: {
  statuses?: (Status | 409)[];
  people?: Person[];
  folder?: Folder;
  held?: Promise<void>;
} = {}) {
  const calls = {
    connection: 0,
    connect: 0,
    disconnect: 0,
    search: [] as unknown[],
    folder: [] as unknown[],
    downloads: [] as unknown[],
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
    http.get(`${ORIGIN}/api/find/youtube-music`, () => {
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
    // yubal's Downloads list is YouTube Music's.
    expect(screen.queryByRole("heading", { name: "Downloads" })).not.toBeInTheDocument();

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
    expect(
      await screen.findByText("Searching Soulseek. This can take up to 20 seconds."),
    ).toBeInTheDocument();
    release();
    expect(await findPerson("hongkongfooey")).toBeInTheDocument();
    expect(
      screen.queryByText("Searching Soulseek. This can take up to 20 seconds."),
    ).not.toBeInTheDocument();
  });

  test("the same query again is searched again, and its old answer stays meanwhile", async () => {
    const calls = serve();
    const user = await searchFor("tino");
    await findPerson("hongkongfooey");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(calls.search).toHaveLength(2));
    expect(screen.getByRole("heading", { level: 2, name: "hongkongfooey" })).toBeInTheDocument();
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
    expect(screen.getByText("Press Search to look for “tino”.")).toBeInTheDocument();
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
    const flac = within(rossi).getByRole("row", { name: /01 Petit Papa Noël\.flac/ });
    expect(within(flac).getByText("16/44.1kHz")).toBeInTheDocument();
    expect(within(flac).getByText("8.6 MB")).toBeInTheDocument();
    expect(within(flac).getByText("3:07")).toBeInTheDocument();
    const mp3 = within(rossi).getByRole("row", { name: /02 Marinella\.mp3/ });
    expect(within(mp3).getByText("245 Kbps, VBR")).toBeInTheDocument();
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
    expect(screen.queryByRole("button", { name: "Download" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("checkbox", { name: "b.mp3" }));
    await user.click(screen.getByRole("checkbox", { name: "Every file in No folder" }));
    await user.click(screen.getByRole("checkbox", { name: "a.mp3" }));
    const download = screen.getByRole("button", { name: "Download" });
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
    await user.click(screen.getByRole("button", { name: "Download" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That person is offline. Try again later.",
    );
  });

  test("more files than one request takes is said, not sent", async () => {
    const many = Array.from({ length: 1001 }, (_, i) => file(`${i}.mp3`, { size: 1 }));
    const calls = serve({ people: [person("hoarder", { folders: [{ path: XMAS, files: many }] })] });
    const user = await searchFor("tino");
    await user.click(await screen.findByRole("checkbox", { name: `Every file in ${XMAS}` }));
    const download = screen.getByRole("button", { name: "Download" });
    expect(download).toHaveAttribute("aria-disabled", "true");
    expect(download).toHaveAccessibleDescription(
      `1001 files${SEP}1.0 KB 1,000 files at most per download.`,
    );
    await user.click(download);
    expect(calls.downloads).toHaveLength(0);
    // One fewer is sent.
    await user.click(screen.getByRole("checkbox", { name: "0.mp3" }));
    expect(download).toHaveAccessibleDescription(`1000 files${SEP}1.0 KB`);
    expect(download).not.toHaveAttribute("aria-disabled");
    await user.click(download);
    await waitFor(() => expect(calls.downloads).toHaveLength(1));
  });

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
    const download = screen.getByRole("button", { name: "Download" });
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
  });

  test("people with no free slot are hidden until the switch is turned off", async () => {
    serve({ people: [person("open"), person("full", { free_slot: false })] });
    const user = await searchFor("tino");
    await findPerson("open");
    expect(screen.getByText("2 people · Soulseek")).toBeInTheDocument();
    const hide = screen.getByRole("switch", { name: "Hide people with no free slot" });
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
    const names = () =>
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
    expect(names()).toEqual(["fast-long", "slow-short"]);
    await user.click(screen.getByRole("button", { name: "Queue" }));
    expect(names()).toEqual(["slow-short", "fast-long"]);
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

  test("five cards, then Show more; the button stays when everyone is shown", async () => {
    serve({ people: Array.from({ length: 7 }, (_, i) => person(`p${i}`)) });
    const user = await searchFor("tino");
    await findPerson("p0");
    expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(5);
    const more = screen.getByRole("button", { name: "Show more (2 left)" });
    await user.click(more);
    expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(7);
    expect(more).toHaveTextContent("Everyone is shown");
    expect(more).toHaveAttribute("aria-disabled", "true");
    expect(more).toHaveFocus();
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
});
