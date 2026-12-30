import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import type { ActivityRow } from "@/api/useActivity";
import { ActivityButton } from "@/components/shell/ActivityPopover";
import { renderWithProviders } from "@/test/render";

let rows: ActivityRow[] = [];
const dismiss = vi.fn();

vi.mock("@/api/useActivity", () => ({
  useActivity: () => ({
    rows,
    runningCount: rows.filter((row) => row.state === "running").length,
  }),
  useActivityDismissals: () => ({ dismissed: new Set<string>(), dismiss }),
}));

const runningLyrics: ActivityRow = {
  id: "lyrics:L1",
  kind: "lyrics",
  label: "Lyrics backfill",
  scope: "library",
  state: "running",
  progress: { done: 3, total: 10 },
  href: "/settings",
};

const runningImport: ActivityRow = {
  id: "import:j1",
  kind: "import",
  label: "Import",
  state: "running",
  countsText: "2 awaiting review",
  href: "/import?job=j1",
};

const failedReorganize: ActivityRow = {
  id: "reorganize:r1",
  kind: "reorganize",
  label: "Reorganize",
  scope: "library",
  state: "failed",
  countsText: "library locked",
  href: "/settings",
};

const doneArtistArt: ActivityRow = {
  id: "artist-art:a1",
  kind: "artist-art",
  label: "Writing artist art",
  scope: "library",
  state: "done",
  countsText: "4 written",
  href: "/settings/metadata",
};

/** Where the router is, so a followed "View" link shows. */
function Where() {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

describe("ActivityButton", () => {
  beforeEach(() => {
    rows = [];
    dismiss.mockClear();
  });

  it("shows no badge and no pulse when nothing is running", () => {
    renderWithProviders(<ActivityButton />);
    const trigger = screen.getByRole("button", { name: /^Activity/ });
    expect(trigger).toHaveTextContent("");
    expect(trigger.querySelector("svg")).not.toHaveClass(
      "motion-safe:animate-pulse",
    );
  });

  it("shows the running count badge and pulses the icon while jobs run", () => {
    rows = [runningLyrics, runningImport];
    renderWithProviders(<ActivityButton />);
    const trigger = screen.getByRole("button", { name: /^Activity/ });
    expect(within(trigger).getByText("2")).toBeInTheDocument();
    expect(trigger.querySelector("svg")).toHaveClass(
      "motion-safe:animate-pulse",
    );
  });

  it("opens a popover listing one JobProgress row per job", async () => {
    rows = [runningLyrics, runningImport];
    renderWithProviders(<ActivityButton />);

    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));

    expect(await screen.findByText("Lyrics backfill")).toBeInTheDocument();
    expect(screen.getByText("3 / 10")).toBeInTheDocument();
    expect(screen.getByText("2 awaiting review")).toBeInTheDocument();
    const viewLinks = screen.getAllByRole("link", { name: "View" });
    expect(viewLinks[1]).toHaveAttribute("href", "/import?job=j1");
    // No Stop affordance in Phase 2 — the stop mutations stay on Settings.
    expect(
      screen.queryByRole("button", { name: "Stop" }),
    ).not.toBeInTheDocument();
  });

  it("sizes the dismiss glyph on the inline step, not the icon-xs 12px", async () => {
    rows = [runningLyrics, failedReorganize];
    renderWithProviders(<ActivityButton />);

    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));
    await screen.findByText("Reorganize");
    const svg = screen
      .getByRole("button", { name: "Dismiss Reorganize" })
      .querySelector("svg");
    // `icon-xs` carries `[&_svg:not([class*='size-'])]:size-3`, so an unsized
    // glyph renders 12px and Phosphor light draws a 0.563px hairline. The
    // button keeps its own box; only the glyph moves. Owner's call 2026-09-20.
    expect(svg).not.toBeNull();
    expect(svg?.getAttribute("class")).toContain("size-4");
  });

  it("offers a Dismiss button on done and failed rows, never on running ones, wired to the dismissals store", async () => {
    rows = [runningLyrics, failedReorganize, doneArtistArt];
    renderWithProviders(<ActivityButton />);

    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));
    await screen.findByText("Reorganize");

    // The accessible name carries the job label so multiple finished rows
    // stay distinguishable to screen-reader users.
    const dismissButtons = screen.getAllByRole("button", { name: /^Dismiss/ });
    expect(
      dismissButtons.map((button) => button.getAttribute("aria-label")),
    ).toEqual(["Dismiss Reorganize", "Dismiss Writing artist art"]);

    await userEvent.click(dismissButtons[1]!);
    expect(dismiss).toHaveBeenLastCalledWith("artist-art:a1");
    await userEvent.click(dismissButtons[0]!);
    expect(dismiss).toHaveBeenLastCalledWith("reorganize:r1");
  });

  it("dismisses one row per press: not on the second click of a double-click", async () => {
    // Only the click count: jsdom has no layout, so the row that moves up under
    // the pointer (the reason for this) can only be seen in a browser.
    rows = [failedReorganize, doneArtistArt];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);

    await user.click(screen.getByRole("button", { name: /^Activity/ }));
    const button = await screen.findByRole("button", { name: "Dismiss Reorganize" });

    fireEvent.click(button, { detail: 2 });
    expect(dismiss).not.toHaveBeenCalled();
    fireEvent.click(button, { detail: 1 });
    expect(dismiss).toHaveBeenCalledTimes(1);

    // A key press is a click with a count of 0.
    button.focus();
    await user.keyboard("{Enter}");
    expect(dismiss).toHaveBeenCalledTimes(2);
    await user.keyboard(" ");
    expect(dismiss).toHaveBeenCalledTimes(3);
  });

  it("follows a View link once per press: not on the second click of a double-click", async () => {
    rows = [runningLyrics, runningImport];
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <ActivityButton />
        <Where />
      </>,
    );
    const where = screen.getByTestId("where");
    const openLinks = async () => {
      await user.click(screen.getByRole("button", { name: /^Activity/ }));
      return screen.findAllByRole("link", { name: "View" });
    };

    const [lyrics] = await openLinks();
    // `false` is a prevented default: the browser would otherwise load the href
    // itself, whatever the router does.
    expect(fireEvent.click(lyrics!, { detail: 2 })).toBe(false);
    expect(where).toHaveTextContent(/^\/$/);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(lyrics!, { detail: 1 });
    expect(where).toHaveTextContent(/^\/settings$/);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    // A key press is a click with a count of 0.
    const [, importJob] = await openLinks();
    importJob!.focus();
    await user.keyboard("{Enter}");
    expect(where).toHaveTextContent("/import?job=j1");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("leaves 16px of a phone's width free on each side in the maximum it takes from Radix", async () => {
    // Radix works this number out from the viewport width, which jsdom can be
    // told. That the popover then fits is for a browser to say.
    const viewport = vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(320);
    onTestFinished(() => viewport.mockRestore());
    renderWithProviders(<ActivityButton />);
    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));

    const popover = await screen.findByRole("dialog");
    const wrapper = popover.closest<HTMLElement>("[data-radix-popper-content-wrapper]");
    await waitFor(() =>
      expect(wrapper?.style.getPropertyValue("--radix-popper-available-width")).toBe("288px"),
    );
    expect(popover).toHaveClass("w-96", "max-w-(--radix-popover-content-available-width)");
  });

  it("shows the empty state and nothing under it", async () => {
    renderWithProviders(<ActivityButton />);

    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));

    const popover = await screen.findByRole("dialog");
    expect(popover).toHaveTextContent(/^Nothing running\.$/);
    expect(popover.children).toHaveLength(1);
  });
});
