import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import { YubalPanel } from "@/components/settings/YubalPanel";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

const SETTINGS = `${window.location.origin}/api/yubal/settings`;
const TEST_URL = `${window.location.origin}/api/yubal/test`;

function settings(baseUrl: string) {
  return { base_url: baseUrl, configured: baseUrl !== "" };
}

describe("YubalPanel", () => {
  test("a settings read that fails says so, and Retry reads them again", async () => {
    let reads = 0;
    server.use(
      http.get(SETTINGS, () => {
        reads += 1;
        return reads === 1
          ? new HttpResponse(null, { status: 500 })
          : HttpResponse.json(settings("http://yubal:8000"));
      }),
    );
    renderWithProviders(<YubalPanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t load yubal settings.");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("textbox", { name: "Base URL" })).toHaveValue(
      "http://yubal:8000",
    );
    expect(reads).toBe(2);
  });

  test("shows the saved address under a yubal heading", async () => {
    server.use(http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))));
    renderWithProviders(<YubalPanel />);
    expect(await screen.findByRole("heading", { level: 2, name: "yubal" })).toBeInTheDocument();
    expect(await screen.findByRole("textbox", { name: "Base URL" })).toHaveValue(
      "http://yubal:8000",
    );
  });

  test("Save sends the address and confirms", async () => {
    let saved = "";
    const bodies: unknown[] = [];
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings(saved))),
      http.put(SETTINGS, async ({ request }) => {
        const body = (await request.json()) as { base_url: string };
        bodies.push(body);
        saved = body.base_url;
        return HttpResponse.json(settings(saved));
      }),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const field = await screen.findByRole("textbox", { name: "Base URL" });
    await user.type(field, "http://192.168.1.10:3010");
    // Test checks the SAVED address, so it waits for a Save.
    expect(screen.getByRole("button", { name: "Test connection" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("yubal settings saved.")).toBeInTheDocument();
    expect(bodies).toEqual([{ base_url: "http://192.168.1.10:3010" }]);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled(),
    );
  });

  // The server saves the address stripped. The field takes the saved value,
  // so a padded one does not stay "unsaved" and Test does not stay disabled.
  test("after Save the field shows the address as saved", async () => {
    let saved = "";
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings(saved))),
      http.put(SETTINGS, async ({ request }) => {
        const body = (await request.json()) as { base_url: string };
        saved = body.base_url.trim();
        return HttpResponse.json(settings(saved));
      }),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const field = await screen.findByRole("textbox", { name: "Base URL" });
    await user.type(field, "  http://yubal:8000  ");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(field).toHaveValue("http://yubal:8000"));
    expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled();
  });

  // The stripped reply can EQUAL the address already saved, which changes no
  // saved value and so never reseeds the editor: the field takes the reply
  // itself, or it would keep the space, stay dirty, and Test connection
  // would stay disabled forever.
  test("saving the saved address with a space typed at the end clears the dirty state", async () => {
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.put(SETTINGS, async ({ request }) => {
        const body = (await request.json()) as { base_url: string };
        return HttpResponse.json(settings(body.base_url.trim()));
      }),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const field = await screen.findByRole("textbox", { name: "Base URL" });
    await user.type(field, " ");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(field).toHaveValue("http://yubal:8000"));
    expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled();
  });

  // aria-disabled while pending, not disabled: a disabled button drops
  // keyboard focus to <body>.
  test("Save and Test keep keyboard focus while they run", async () => {
    let releaseSave = () => {};
    let releaseTest = () => {};
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.put(SETTINGS, async () => {
        await new Promise<void>((resolve) => {
          releaseSave = resolve;
        });
        return HttpResponse.json(settings("http://yubal:8000"));
      }),
      http.post(TEST_URL, async () => {
        await new Promise<void>((resolve) => {
          releaseTest = resolve;
        });
        return HttpResponse.json({ ok: true, error: null });
      }),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const save = await screen.findByRole("button", { name: "Save" });
    await user.click(save);
    await waitFor(() => expect(save).toHaveAttribute("aria-disabled", "true"));
    expect(save).toHaveFocus();
    releaseSave();
    await screen.findByText("yubal settings saved.");

    const testButton = screen.getByRole("button", { name: "Test connection" });
    await user.click(testButton);
    await waitFor(() => expect(testButton).toHaveAttribute("aria-disabled", "true"));
    expect(testButton).toHaveFocus();
    releaseTest();
    expect(await screen.findByText("Connected to yubal.")).toBeInTheDocument();
  });

  test("a second press while Save runs sends nothing more", async () => {
    const bodies: unknown[] = [];
    let release = () => {};
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.put(SETTINGS, async ({ request }) => {
        bodies.push(await request.json());
        await new Promise<void>((resolve) => {
          release = resolve;
        });
        return HttpResponse.json(settings("http://yubal:8000"));
      }),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const save = await screen.findByRole("button", { name: "Save" });
    await user.click(save);
    await waitFor(() => expect(bodies).toHaveLength(1));
    await user.click(save);
    await user.keyboard("{Enter}");
    release();
    await screen.findByText("yubal settings saved.");
    expect(bodies).toHaveLength(1);
  });

  test("Test says connected in one line", async () => {
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.post(TEST_URL, () => HttpResponse.json({ ok: true, error: null })),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Connected to yubal.");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("Test shows the server's own reason when it can't connect", async () => {
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.post(TEST_URL, () =>
        HttpResponse.json({
          ok: false,
          error: "Something answered at that address, but it isn’t yubal.",
        }),
      ),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Something answered at that address, but it isn’t yubal.",
    );
    expect(screen.queryByText("Connected to yubal.")).not.toBeInTheDocument();
  });

  test("a Test whose request fails outright shows a fallback line", async () => {
    server.use(
      http.get(SETTINGS, () => HttpResponse.json(settings("http://yubal:8000"))),
      http.post(TEST_URL, () => new HttpResponse(null, { status: 502 })),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Connection test failed. Check the URL.",
    );
  });
});
