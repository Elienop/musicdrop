import { useLayoutEffect, useRef } from "react";

/**
 * Moves focus to the first row a "Show more" adds, as the Find music lists do.
 * The button goes away with the last page, and focus would drop to the page
 * body with it.
 *
 * The rows come from the server, so they land some time after the press. By then
 * the reader may have moved on, and focus is only taken from the button itself
 * (or from the body, which is where a press leaves it in Safari). A read that
 * fails adds no rows, and focus stays on the button.
 *
 * @param count how many rows the list shows now.
 */
export function useFocusFirstNew(count: number) {
  const listRef = useRef<HTMLUListElement>(null);
  const asked = useRef<{ from: number; button: HTMLElement } | null>(null);

  useLayoutEffect(() => {
    const request = asked.current;
    if (request === null || count <= request.from) return;
    asked.current = null;
    const active = document.activeElement;
    if (active !== request.button && active !== document.body) return;
    const row = listRef.current?.children[request.from];
    // A job is named by its heading; a plain line is its own target.
    const target = row?.querySelector<HTMLElement>("h3") ?? row;
    if (target instanceof HTMLElement) target.focus();
  }, [count]);

  return {
    listRef,
    /** Call with the pressed button just before the longer list is shown. */
    expectMore: (button: HTMLElement) => {
      asked.current = { from: count, button };
    },
  };
}
