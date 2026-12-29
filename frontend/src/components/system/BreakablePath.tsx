import { Fragment } from "react";

/** A folder path with a `<wbr>` after each separator that has a component
 * before it, so a line can break after a separator rather than mid-component,
 * and a root slash is never stranded at a line end. Adds no text, so
 * `textContent` is the raw path. The caller's element keeps the class that
 * splits a component longer than its line (`break-words`, `wrap-anywhere`).
 *
 * `separator`: `/` for this server's own paths, where a folder's name may hold
 * a `\`; `\` for a Soulseek peer's, which slskd passes on Windows-style.
 *
 * Split on the string, not a lookbehind: Vite's default target promises
 * Safari 16.0-16.3, which cannot parse one. */
export function BreakablePath({
  path,
  separator = "/",
}: Readonly<{ path: string; separator?: "/" | "\\" }>) {
  const parts = path.split(separator);
  return parts.map((part, i) => {
    const last = i === parts.length - 1;
    return (
      <Fragment key={`${i}:${part}`}>
        {last ? part : `${part}${separator}`}
        {!last && part !== "" && <wbr />}
      </Fragment>
    );
  });
}
