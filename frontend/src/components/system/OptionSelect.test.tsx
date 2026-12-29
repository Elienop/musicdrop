import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, test, vi } from "vitest";

import { OptionSelect } from "@/components/system/OptionSelect";
import { pickOption } from "@/test/select";

type Status = "" | "all" | "failed";

const STATUSES: { value: Status; label: string }[] = [
  { value: "", label: "Needs attention" },
  { value: "all", label: "All" },
  { value: "failed", label: "Failed" },
];

function Harness({ onChange }: Readonly<{ onChange?: (value: Status) => void }>) {
  const [value, setValue] = useState<Status>("");
  return (
    <OptionSelect
      aria-label="Filter by status"
      options={STATUSES}
      value={value}
      onChange={(next) => {
        onChange?.(next);
        setValue(next);
      }}
    />
  );
}

const trigger = () => screen.getByRole("combobox", { name: "Filter by status" });

describe("OptionSelect", () => {
  test("lists every option in order, with the current one checked", async () => {
    render(<Harness />);
    expect(screen.queryByRole("option")).not.toBeInTheDocument();

    await userEvent.click(trigger());

    const options = await screen.findAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Needs attention", "All", "Failed"]);
    expect(options.map((o) => o.dataset.state)).toEqual(["checked", "unchecked", "unchecked"]);
  });

  test('an option whose value is "" reads as a choice, not as an empty field', () => {
    render(<Harness />);
    expect(trigger()).toHaveTextContent("Needs attention");
    // Radix shows a placeholder for the value "": blank, and marked with this.
    expect(trigger()).not.toHaveAttribute("data-placeholder");
  });

  test('hands back the option\'s own value, "" included', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);

    await pickOption(trigger(), "Failed");
    expect(trigger()).toHaveTextContent("Failed");
    await pickOption(trigger(), "Needs attention");
    expect(trigger()).toHaveTextContent("Needs attention");

    expect(onChange.mock.calls).toEqual([["failed"], [""]]);
  });

  test("a numeric value stays a number", async () => {
    const onChange = vi.fn();
    render(
      <OptionSelect
        aria-label="Size"
        options={[
          { value: 48, label: "48 per page" },
          { value: 96, label: "96 per page" },
        ]}
        value={48}
        onChange={onChange}
      />,
    );
    await pickOption(screen.getByRole("combobox", { name: "Size" }), "96 per page");
    expect(onChange).toHaveBeenCalledExactlyOnceWith(96);
  });

  test("works from the keyboard: open, arrow, Enter, and focus returns", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    await user.tab();
    expect(trigger()).toHaveFocus();

    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(screen.getByRole("option", { name: "Needs attention" })).toHaveFocus(),
    );
    await user.keyboard("{ArrowDown}");
    await waitFor(() => expect(screen.getByRole("option", { name: "All" })).toHaveFocus());
    await user.keyboard("{Enter}");

    expect(onChange).toHaveBeenCalledExactlyOnceWith("all");
    await waitFor(() => expect(trigger()).toHaveFocus());
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  test("typing jumps to the option that starts with it", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(trigger());
    await screen.findByRole("listbox");
    await user.keyboard("f");
    await waitFor(() => expect(screen.getByRole("option", { name: "Failed" })).toHaveFocus());
  });

  test("typing follows the labels on screen after they changed under the same values", async () => {
    // What a re-search does to the candidate list: the values are indexes.
    const onChange = vi.fn();
    const list = (...labels: string[]) => (
      <OptionSelect
        aria-label="Release"
        options={labels.map((label, value) => ({ value, label }))}
        value={0}
        onChange={onChange}
      />
    );
    const { rerender } = render(list("97% · MusicBrainz", "85% · Discogs", "71% · Deezer"));
    rerender(list("99% · Discogs", "62% · MusicBrainz", "88% · Spotify"));

    screen.getByRole("combobox", { name: "Release" }).focus();
    await userEvent.keyboard("8");
    expect(onChange.mock.calls).toEqual([[2]]);
  });

  test("an option added above while the list is open leaves focus on its row", async () => {
    const user = userEvent.setup();
    const list = (...titles: string[]) => (
      <OptionSelect
        aria-label="Library"
        options={titles.map((title) => ({ value: title, label: title }))}
        value="Music"
        onChange={() => {}}
      />
    );
    const { rerender } = render(list("Music", "Vinyl"));
    await user.click(screen.getByRole("combobox", { name: "Library" }));
    await waitFor(() => expect(screen.getByRole("option", { name: "Music" })).toHaveFocus());
    await user.keyboard("{ArrowDown}");
    await waitFor(() => expect(screen.getByRole("option", { name: "Vinyl" })).toHaveFocus());

    rerender(list("Jazz", "Music", "Vinyl"));
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Jazz",
      "Music",
      "Vinyl",
    ]);
    expect(screen.getByRole("option", { name: "Vinyl" })).toHaveFocus();
  });

  test("Escape closes without choosing and gives focus back", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    await user.click(trigger());
    await screen.findByRole("listbox");
    await user.keyboard("{ArrowDown}{Escape}");

    await waitFor(() => expect(screen.queryByRole("listbox")).not.toBeInTheDocument());
    expect(onChange).not.toHaveBeenCalled();
    await waitFor(() => expect(trigger()).toHaveFocus());
  });

  test("disabled: it does not open", async () => {
    render(
      <OptionSelect
        aria-label="Filter by status"
        options={STATUSES}
        value=""
        onChange={() => {}}
        disabled
      />,
    );
    expect(trigger()).toBeDisabled();
    await userEvent.click(trigger());
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  test("a <label htmlFor> names it", () => {
    render(
      <>
        <label htmlFor="section">Library section</label>
        <OptionSelect id="section" options={STATUSES} value="" onChange={() => {}} />
      </>,
    );
    expect(screen.getByRole("combobox", { name: "Library section" })).toBeInTheDocument();
  });

  test("className and size reach the trigger", () => {
    render(
      <OptionSelect
        aria-label="Filter by status"
        options={STATUSES}
        value=""
        onChange={() => {}}
        size="sm"
        className="w-44"
      />,
    );
    expect(trigger()).toHaveAttribute("data-size", "sm");
    expect(trigger()).toHaveClass("w-44");
    expect(trigger()).not.toHaveClass("w-fit"); // the default it replaces
  });

  test("nothing in the open list is labelled by an id that does not exist", async () => {
    render(<Harness />);
    await userEvent.click(trigger());
    const list = await screen.findByRole("listbox");
    const ids = [...list.querySelectorAll("[aria-labelledby]")].flatMap((el) =>
      (el.getAttribute("aria-labelledby") ?? "").split(" "),
    );
    expect(ids).toHaveLength(STATUSES.length); // one per option, so not vacuous
    expect(ids.filter((id) => document.getElementById(id) === null)).toEqual([]);
  });

  test("the list is capped at the room the window has, and long text wraps", async () => {
    render(<Harness />);
    await userEvent.click(trigger());
    // Radix sets this variable only in popper position; jsdom has no layout, so
    // the classes are what a test can hold on to.
    const list = await screen.findByRole("listbox");
    expect(list).toHaveClass(
      "max-w-(--radix-select-content-available-width)",
      "wrap-anywhere",
    );
    expect(list.style.getPropertyValue("--radix-select-content-available-width")).not.toBe("");
  });

  test("the check mark is the app's violet, and a long choice ends in an ellipsis", async () => {
    render(<Harness />);
    expect(trigger()).toHaveClass("*:data-[slot=select-value]:truncate");
    await userEvent.click(trigger());
    const current = await screen.findByRole("option", { name: "Needs attention" });
    expect(current.querySelector("svg")).toHaveClass("text-primary-light");
  });
});
