import { useQueries, type UseQueryResult } from "@tanstack/react-query";
import { useId, useState } from "react";

import {
  MAX_DOWNLOAD_FILES,
  type SoulseekFolder,
  type SoulseekPerson,
  soulseekFolderQuery,
  useSoulseekDownload,
} from "@/api/useSoulseek";
import { Downloads, Expand, Folder, Search, Spinner, Success } from "@/components/icons";
import { BreakablePath } from "@/components/system/BreakablePath";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatBytes, plural, SEGMENT_SEP } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  fileFacts,
  fileKey,
  folderTick,
  formatAttributes,
  formatLength,
  newFileCount,
  personFacts,
  queuedLine,
  sortFiles,
  tickedFiles,
  withRead,
} from "@/pages/find/soulseekFiles";

/** Hidden below `sm`, where the file cell carries them on a line of its own.
 * The header's cells take this alone and keep the primitive's `align-middle`:
 * a header cell is 40 px tall with no padding above its word, so `align-top`
 * would put the word on the table's top edge. */
const WIDE_ONLY = "hidden sm:table-cell";

/** A body cell of those columns. `align-top` (over the primitive's
 * `align-middle`): a row is two lines or more when a name wraps, and every
 * cell keeps to the name's first line rather than centring on the whole row. */
const WIDE_CELL = cn(WIDE_ONLY, "align-top");

/**
 * One person who answered a Soulseek search, as slskd's page shows them: the
 * name, then upload speed, free slot and queue; each folder its own table
 * with a box that ticks the whole folder and one per file; and, once files
 * are ticked, Download with their count and size.
 *
 * The ticks live with the results (`ticked`, `onTick`), so a card that sorting
 * or "Show more" takes off screen keeps them, until the next search. A folder
 * read again with "Search for additional files in this folder" lasts as long:
 * it comes from the query cache, under the search for `q`
 * ({@link soulseekFolderQuery}), so it outlives the card but not the search. A
 * tick whose file is no longer listed is not counted ({@link tickedFiles}). A
 * file the search listed keeps the search's details when the read gives none
 * ({@link withRead}).
 *
 * Folding hides the folders but keeps them mounted (`hidden`), for the same
 * reason. `folded` is the page's "Fold results"; the name's button folds or
 * opens this card alone until that switch moves again.
 *
 * Peer text (the name, folder paths, file names) is a stranger's: each sits
 * in a `<bdi>`, so right-to-left or override characters cannot reorder the
 * line around it, and it wraps anywhere rather than widening the page.
 */
export function SoulseekPersonCard({
  q,
  person,
  folded,
  ticked,
  onTick,
}: Readonly<{
  /** The search these results answer. */
  q: string;
  person: SoulseekPerson;
  folded: boolean;
  ticked: ReadonlySet<string>;
  onTick: (keys: readonly string[], on: boolean) => void;
}>) {
  const [open, setOpen] = useState(!folded);
  const [shownFolded, setShownFolded] = useState(folded);
  if (folded !== shownFolded) {
    setShownFolded(folded);
    setOpen(!folded);
  }
  const contentId = useId();

  const reads = useQueries({
    queries: person.folders.map((folder) =>
      soulseekFolderQuery(q, person.username, folder.path),
    ),
  });
  const folders = person.folders.map((listed, i) => {
    const read = reads[i]?.data;
    return read === undefined ? listed : withRead(listed, read);
  });
  const download = useSoulseekDownload();

  function handleTick(keys: readonly string[], on: boolean) {
    // The line under Download speaks for the last send; a new choice clears
    // it. Not while a send is running: a reset would drop its answer.
    if (!download.isPending) download.reset();
    onTick(keys, on);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          {/* `leading-snug`: CardTitle's `leading-none` would set a long name's
              wrapped lines touching. */}
          <h2 className="leading-snug">
            <button
              type="button"
              aria-expanded={open}
              aria-controls={contentId}
              onClick={() => setOpen((was) => !was)}
              className="focus-ring flex min-w-0 items-start gap-2 rounded-sm text-left"
            >
              {/* One line box tall (`h-lh`), so the caret centres on the
                  name's first line, however many lines the name takes. */}
              <span className="flex h-lh shrink-0 items-center">
                <Expand
                  aria-hidden="true"
                  className={cn("size-4 transition-transform", !open && "-rotate-90")}
                />
              </span>
              <bdi className="min-w-0 wrap-anywhere">{person.username}</bdi>
            </button>
          </h2>
        </CardTitle>
        <CardDescription>{personFacts(person)}</CardDescription>
      </CardHeader>
      <CardContent id={contentId} hidden={!open}>
        <div className="flex flex-col gap-6">
          {person.folders.map((listed, i) => (
            <FolderTable
              key={listed.path}
              folder={folders[i] ?? listed}
              listed={listed}
              read={reads[i]}
              ticked={ticked}
              onTick={handleTick}
            />
          ))}
        </div>
      </CardContent>
      <DownloadFooter
        username={person.username}
        files={tickedFiles(folders, ticked)}
        download={download}
      />
    </Card>
  );
}

/** The line under a folder's table: empty before any read; while one runs,
 * that it is looking; then the answer: the failure (the backend's line; the
 * files already listed stay), that it found nothing the search had not
 * listed, or how many files it found that the search had not. The line always
 * changes at the press and again at the answer, so the answer is announced
 * even when it is the same as the last one, and a retry keeps a line in place
 * rather than emptying it. "While one runs" comes first: a read that failed
 * after one that succeeded keeps its error AND its data while it runs again
 * (TanStack resets only a query with no data to pending). */
function readLine(read: UseQueryResult<SoulseekFolder> | undefined, listed: SoulseekFolder): string {
  if (read === undefined) return "";
  if (read.isFetching) return "Looking for more files…";
  if (read.isError) return read.error.message;
  if (!read.isSuccess) return "";
  const found = newFileCount(listed, read.data);
  if (found === 0) return "No other files in this folder.";
  return `${found.toLocaleString("en-US")} more ${plural(found, "file")}.`;
}

function FolderTable({
  folder,
  listed,
  read,
  ticked,
  onTick,
}: Readonly<{
  /** The folder as shown: the search's listing, or its last read over it. */
  folder: SoulseekFolder;
  /** The folder as the search listed it. */
  listed: SoulseekFolder;
  read: UseQueryResult<SoulseekFolder> | undefined;
  ticked: ReadonlySet<string>;
  onTick: (keys: readonly string[], on: boolean) => void;
}>) {
  const headingId = useId();
  const boxId = useId();
  const files = sortFiles(folder.files);
  const keys = files.map((file) => fileKey(folder.path, file.name));
  // Files outside any folder have no path to show, and no folder slskd can
  // list: it answers 400 to an empty one (slskd 0.26.2,
  // `UsersController.cs:192-194`).
  const label = folder.path === "" ? "No folder" : folder.path;
  const readable = folder.path !== "";
  const reading = read?.isFetching === true;
  const line = readLine(read, listed);
  // The line as it was at the last press: its text keeps its height while the
  // read runs. State, because TanStack drops the failure at the press when the
  // folder has never been read (see `readLine`), and its words, so how many
  // lines they take, are the backend's.
  const [lineAtPress, setLineAtPress] = useState("");

  function handleRead() {
    // aria-disabled while reading: Enter and Space still arrive.
    if (reading) return;
    setLineAtPress(line);
    void read?.refetch();
  }

  // Not a `<section>` named by its heading: every folder of every card would
  // be a landmark. The heading and the table it names are enough.
  return (
    <div className="flex flex-col gap-2">
      <h3 id={headingId} className="flex min-w-0 items-start gap-2 text-sm font-medium">
        <Folder aria-hidden="true" className="text-muted-foreground mt-0.5 size-4 shrink-0" />
        {/* Breaks after a `\` or at a space; mid-word only when the word is
            longer than the line. */}
        <bdi className="min-w-0 wrap-anywhere">
          <BreakablePath path={label} separator={"\\"} />
        </bdi>
      </h3>
      {/* `overflow-hidden`: the rows' hover fill would otherwise square off
          the rounded corners. Focus rings sit inside the cells' padding. */}
      <div className="overflow-hidden rounded-lg border">
        <Table aria-labelledby={headingId}>
          <TableHeader>
            <TableRow>
              <TableHead className="w-8">
                <Checkbox
                  checked={folderTick(keys, ticked)}
                  onCheckedChange={(checked) => onTick(keys, checked === true)}
                  disabled={keys.length === 0}
                  aria-label={`Every file in ${label}`}
                />
              </TableHead>
              <TableHead className="w-full">File</TableHead>
              <TableHead className={WIDE_ONLY}>Size</TableHead>
              <TableHead className={WIDE_ONLY}>Attributes</TableHead>
              <TableHead className={WIDE_ONLY}>Length</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {files.map((file, i) => {
              const key = keys[i] ?? file.name;
              const on = ticked.has(key);
              return (
                <TableRow key={key} data-state={on ? "selected" : undefined}>
                  <TableCell className="align-top">
                    <Checkbox
                      id={`${boxId}-${i}`}
                      checked={on}
                      onCheckedChange={(checked) => onTick([key], checked === true)}
                    />
                  </TableCell>
                  {/* Wraps anywhere: a table cell is `nowrap` by default, and
                      a long name would widen the table past the screen. The
                      name is the box's label, so tapping it ticks the file. */}
                  <TableCell className="whitespace-normal wrap-anywhere">
                    <label htmlFor={`${boxId}-${i}`}>
                      <bdi>{file.name}</bdi>
                    </label>
                    <span className="text-muted-foreground block text-xs tabular-nums sm:hidden">
                      {fileFacts(file)}
                    </span>
                  </TableCell>
                  <TableCell className={cn(WIDE_CELL, "tabular-nums")}>
                    {formatBytes(file.size)}
                  </TableCell>
                  <TableCell className={WIDE_CELL}>{formatAttributes(file)}</TableCell>
                  <TableCell className={cn(WIDE_CELL, "tabular-nums")}>
                    {formatLength(file.length)}
                  </TableCell>
                </TableRow>
              );
            })}
            {files.length === 0 && (
              <TableRow>
                <TableCell colSpan={5} className="text-muted-foreground">
                  No files to download.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
        {/* The label wraps (`h-auto whitespace-normal`): on a phone it is
            wider than the card. Muted, a quiet footer as on slskd's page: the
            ghost button sets no colour of its own, and its hover brings the
            foreground back. Not for "No folder", which slskd cannot list. */}
        {readable && (
          <div className="text-muted-foreground border-t p-1">
            <Button
              variant="ghost"
              size="sm"
              onClick={handleRead}
              aria-disabled={reading || undefined}
              aria-describedby={headingId}
              className={cn(
                "h-auto min-h-8 w-full whitespace-normal",
                "aria-disabled:pointer-events-none aria-disabled:opacity-50",
              )}
            >
              {reading ? (
                <Spinner className="animate-spin" aria-hidden="true" />
              ) : (
                <Search aria-hidden="true" />
              )}
              Search for additional files in this folder
            </Button>
          </div>
        )}
      </div>
      {/* Muted and polite (`output` is a status): a failed optional read is
          no alarm, and nothing moves focus. Mounted all along so the line is
          announced; empty (before the first read), it is out of the flow
          (`sr-only`) and adds no gap.
          While a read runs, the last line stays in the same grid cell as an
          invisible `::after`, so a failure that took two lines on a phone
          still takes two and the next folder does not move. Outside the
          `output` and `visibility: hidden`, it is neither shown nor read. */}
      {readable && (
        <div
          data-held={reading ? lineAtPress : undefined}
          className={cn(
            "grid grid-cols-1 text-sm",
            "after:invisible after:col-start-1 after:row-start-1 after:content-[attr(data-held)]",
            line === "" && "sr-only",
          )}
        >
          <output className="text-muted-foreground col-start-1 row-start-1">{line}</output>
        </div>
      )}
    </div>
  );
}

/** Download, once files are ticked: their count and size beside it (read with
 * the button), the one request for this person, and one line for what slskd
 * did with it. More than one request takes is said instead of sent. The
 * button stays one element through sending, `aria-disabled` rather than
 * `disabled`, so keyboard focus stays. The count is not in the button's label:
 * a label that long is wider than a phone's card, and a button does not wrap. */
function DownloadFooter({
  username,
  files,
  download,
}: Readonly<{
  username: string;
  files: { folder: string; name: string; size: number }[];
  download: ReturnType<typeof useSoulseekDownload>;
}>) {
  const countId = useId();
  const limitId = useId();
  if (files.length === 0 && !download.isPending) return null;

  const tooMany = files.length > MAX_DOWNLOAD_FILES;
  // Sent stays inert until the ticks change (`handleTick` resets it): a
  // second press would only answer "0 queued".
  const inert = tooMany || download.isPending || download.isSuccess;
  const size = files.reduce((total, file) => total + file.size, 0);

  function handleDownload() {
    if (inert) return;
    download.mutate({ username, files });
  }

  return (
    <CardFooter className="flex-wrap gap-x-3 gap-y-2">
      <Button
        size="sm"
        onClick={handleDownload}
        aria-disabled={inert || undefined}
        aria-describedby={tooMany ? `${countId} ${limitId}` : countId}
        // Every card's button would otherwise be just "Download" on Tab.
        aria-label={`Download from ${username}`}
        className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
      >
        {download.isPending ? (
          <Spinner className="animate-spin" aria-hidden="true" />
        ) : (
          <Downloads aria-hidden="true" />
        )}
        Download
      </Button>
      <span id={countId} className="text-muted-foreground text-sm tabular-nums">
        {`${files.length.toLocaleString("en-US")} ${plural(files.length, "file")}${SEGMENT_SEP}${formatBytes(size)}`}
      </span>
      {tooMany && (
        <p id={limitId} className="text-muted-foreground text-sm">
          {`${MAX_DOWNLOAD_FILES.toLocaleString("en-US")} files at most per download.`}
        </p>
      )}
      {/* Empty, it is out of the flow (`empty:sr-only`), so it cannot wrap
          onto a line of its own; mounted all along, so the answer is read.
          The icon sets the answer apart from the count beside Download. */}
      <output className="flex items-center gap-1.5 text-sm empty:sr-only">
        {download.isSuccess && (
          <>
            <Success className="text-success size-4 shrink-0" aria-hidden="true" />
            {queuedLine(download.data)}
          </>
        )}
      </output>
      {download.isError && (
        <p role="alert" className="text-destructive text-sm">
          {download.error.message}
        </p>
      )}
    </CardFooter>
  );
}
