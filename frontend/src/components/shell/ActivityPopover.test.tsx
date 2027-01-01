import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useSyncExternalStore } from "react";
import { useLocation } from "react-router";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import type { ActivityRow } from "@/api/useActivity";
import { ActivityButton } from "@/components/shell/ActivityPopover";
import { renderWithProviders } from "@/test/render";

let rows: ActivityRow[] = [];
const listeners = new Set<() => void>();
const dismiss = vi.fn<(id: string) => void>();

vi.mock("@/api/useActivity", () => ({
  useActivity: () => {
    const current = useSyncExternalStore(
      (listener) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
      () => rows,
    );
    return {
      rows: current,
      runningCount: current.filter((row) => row.state === "running").length,
    };
  },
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

/** Make `dismiss` take the row out, as the real store does. */
function dismissRemovesTheRow() {
  dismiss.mockImplementation((id) => {
    rows = rows.filter((row) => row.id !== id);
    listeners.forEach((listener) => listener());
  });
}

/** Where the router is, so a followed "View" link shows. */
function Where() {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

describe("ActivityButton", () => {
  // jsdom has no Web Animations.
  const animate = vi.fn<Element["animate"]>();

  beforeEach(() => {
    rows = [];
    dismiss.mockReset();
    animate.mockReset();
    HTMLElement.prototype.animate = animate;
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

  it.each([
    ["with nothing to list", []],
    ["under the jobs", [runningLyrics]],
  ])("links to the history %s, and closes behind it", async (_, listed) => {
    rows = listed;
    const user = userEvent.setup();
    renderWithProviders(
      <>
        <ActivityButton />
        <Where />
      </>,
    );
    await user.click(screen.getByRole("button", { name: /^Activity/ }));
    await user.click(await screen.findByRole("link", { name: "See all activity" }));
    expect(screen.getByTestId("where")).toHaveTextContent(/^\/settings\/activity$/);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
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
    // The mock leaves the row in place, and a dismiss moves focus off its button.
    button.focus();
    await user.keyboard(" ");
    expect(dismiss).toHaveBeenCalledTimes(3);
  });

  it("takes focus back from the row a double-click's second press landed on", async () => {
    // In a browser the second mousedown focuses the button that moved up under
    // the pointer; the guard stops its click, and Enter must not dismiss it.
    rows = [failedReorganize, doneArtistArt];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    await user.click(screen.getByRole("button", { name: /^Activity/ }));
    const popover = await screen.findByRole("dialog");
    expect(popover).toHaveAccessibleName("Activity");

    const movedUp = screen.getByRole("button", { name: "Dismiss Writing artist art" });
    movedUp.focus();
    fireEvent.click(movedUp, { detail: 2 });
    expect(popover).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(dismiss).not.toHaveBeenCalled();
  });

  it("keeps focus on the popover itself when a dismissed row takes its button away", async () => {
    dismissRemovesTheRow();
    rows = [failedReorganize, doneArtistArt];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    const trigger = screen.getByRole("button", { name: /^Activity/ });
    await user.click(trigger);
    const popover = await screen.findByRole("dialog");

    // `fireEvent`, so a focus move made only after the row has gone is too late.
    const first = screen.getByRole("button", { name: "Dismiss Reorganize" });
    first.focus();
    fireEvent.click(first, { detail: 1 });
    expect(first).not.toBeInTheDocument();
    expect(popover).toHaveFocus();

    // Tab still reaches what is left.
    await user.tab();
    expect(screen.getByRole("link", { name: "View" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Dismiss Writing artist art" })).toHaveFocus();

    // The last row, by keyboard.
    await user.keyboard("{Enter}");
    expect(popover).toHaveTextContent(/^Nothing running\.See all$/);
    expect(popover).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("dismisses one row while Enter is held down", async () => {
    dismissRemovesTheRow();
    rows = [failedReorganize, doneArtistArt];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    await user.click(screen.getByRole("button", { name: /^Activity/ }));

    (await screen.findByRole("button", { name: "Dismiss Reorganize" })).focus();
    await user.keyboard("{Enter>5/}");
    expect(dismiss.mock.calls).toEqual([["reorganize:r1"]]);
  });

  it("holds the popover's height for a second after a pointer dismiss, not after a key press", async () => {
    // Only the request: jsdom has no layout and no animations, so where the
    // second click of a double-click lands is for a browser to say.
    const height = vi
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(function (this: HTMLElement) {
        return 100 * this.querySelectorAll("li").length;
      });
    onTestFinished(() => height.mockRestore());
    dismissRemovesTheRow();
    rows = [failedReorganize, doneArtistArt];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    await user.click(screen.getByRole("button", { name: /^Activity/ }));
    const popover = await screen.findByRole("dialog");

    await user.click(screen.getByRole("button", { name: "Dismiss Writing artist art" }));
    expect(animate.mock.calls).toEqual([[{ minHeight: ["200px", "200px"] }, 1000]]);
    expect(animate.mock.contexts).toEqual([popover]);

    screen.getByRole("button", { name: "Dismiss Reorganize" }).focus();
    await user.keyboard("{Enter}");
    expect(dismiss).toHaveBeenCalledTimes(2);
    expect(animate).toHaveBeenCalledTimes(1);
  });

  it("opens on the popover itself, with no tooltip up, so one Escape closes it", async () => {
    rows = [failedReorganize];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    await user.click(screen.getByRole("button", { name: /^Activity/ }));

    expect(await screen.findByRole("dialog")).toHaveFocus();
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("names the dismiss button in a tooltip, and the click still dismisses", async () => {
    dismissRemovesTheRow();
    rows = [failedReorganize];
    const user = userEvent.setup();
    renderWithProviders(<ActivityButton />);
    await user.click(screen.getByRole("button", { name: /^Activity/ }));

    const button = await screen.findByRole("button", { name: "Dismiss Reorganize" });
    await user.hover(button);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(/^Dismiss Reorganize$/);

    await user.click(button);
    expect(dismiss.mock.calls).toEqual([["reorganize:r1"]]);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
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

  it("shows the empty state and only the history link under it", async () => {
    renderWithProviders(<ActivityButton />);

    await userEvent.click(screen.getByRole("button", { name: /^Activity/ }));

    const popover = await screen.findByRole("dialog");
    expect(popover).toHaveTextContent(/^Nothing running\.See all$/);
    expect(popover.children).toHaveLength(2);
  });
});
