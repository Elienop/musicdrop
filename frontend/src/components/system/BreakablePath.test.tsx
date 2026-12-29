import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { BreakablePath } from "@/components/system/BreakablePath";

/** The path's pieces between its break opportunities. */
function pieces(element: HTMLElement): string[] {
  const found = [""];
  for (const node of element.childNodes) {
    if (node.nodeName === "WBR") found.push("");
    else found[found.length - 1] += node.textContent ?? "";
  }
  return found;
}

function renderPath(path: string, separator?: "/" | "\\") {
  render(
    <h1>
      <BreakablePath path={path} separator={separator} />
    </h1>,
  );
  return screen.getByRole("heading");
}

describe("BreakablePath", () => {
  test("a Windows-style path can break after each backslash, and only there", () => {
    const path = String.raw`music\Prog_Metal.FLAC\Opeth\AC/DC (2001)\CD 01`;
    const heading = renderPath(path, "\\");
    expect(pieces(heading)).toEqual([
      "music\\",
      "Prog_Metal.FLAC\\",
      "Opeth\\",
      "AC/DC (2001)\\",
      "CD 01",
    ]);
    // The breaks add no text, seen or spoken.
    expect(heading.textContent).toBe(path);
    expect(heading).toHaveAccessibleName(path);
  });

  test("a server path breaks after each slash but the root one; a backslash in a name is a character", () => {
    const heading = renderPath(String.raw`/music/a\b/c`);
    expect(pieces(heading)).toEqual(["/music/", "a\\b/", "c"]);
  });

  test("leading and doubled separators are never left alone on a line", () => {
    const path = String.raw`\\nas\share\\x`;
    const heading = renderPath(path, "\\");
    expect(pieces(heading)).toEqual([String.raw`\\nas` + "\\", "share\\", "\\x"]);
    expect(heading.textContent).toBe(path);
  });
});
