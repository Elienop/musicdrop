import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import { YubalPanel } from "@/components/settings/YubalPanel";
import { server } from "@/test/msw-server";
import { renderWithProviders } from "@/test/render";

const SETTINGS = `${window.location.origin}/api/yubal/settings`;
const TEST_URL = `${window.location.origin}/api/yubal/test`;
const JOBS = `${window.location.origin}/api/yubal/jobs`;

function settings(baseUrl: string) {
  return { base_url: baseUrl, configured: baseUrl !== "" };
}

describe("YubalPanel", () => {
  test("a settings read that fails says so", async () => {
    server.use(http.get(SETTINGS, () => new HttpResponse(null, { status: 500 })));
    renderWithProviders(<YubalPanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t load yubal settings.");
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
      // Save refreshes the Downloads list too (a new address is another yubal).
      http.get(JOBS, () => HttpResponse.json({ jobs: [] })),
    );
    renderWithProviders(<YubalPanel />);
    const user = userEvent.setup();
    const field = await screen.findByRole("textbox", { name: "Base URL" });
    await user.type(field, "http://192.168.8.123:3010");
    // Test checks the SAVED address, so it waits for a Save.
    expect(screen.getByRole("button", { name: "Test connection" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("yubal settings saved.")).toBeInTheDocument();
    expect(bodies).toEqual([{ base_url: "http://192.168.8.123:3010" }]);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled(),
    );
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
