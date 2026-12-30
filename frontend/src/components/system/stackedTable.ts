// A track table that stacks on a phone: below 28rem of row (decisions 39, 41
// and 125: one threshold for every row in the app) the cells that do not fit
// take a second line under the title. A table cell cannot leave its column, so
// in that range the table lays out as a grid: the <table> sets the column
// tracks (each page has its own, so they live with the page) and thead, tbody
// and every tr are subgrids of it, so the columns stay aligned down the list
// as they do in a table.
//
// The query is a MAX, so at 28rem and up none of these classes apply and the
// list keeps its table layout. The container, named `tracks`, is a div around
// the table: CSS Containment says size containment "has no effect" on a table
// or any table-internal box (tr, td, tbody), and a container query needs it, so
// none of them can be the container (measured: each fails even `width >= 0px`).
// The div's width is the row's: the table is `w-full` and, while stacked, never
// wider.

/** For thead, tbody and EVERY tr, section-header rows included: one row left
 * out drops out of the columns. */
export const STACKED_SUBGRID =
  "@max-[28rem]/tracks:col-span-full @max-[28rem]/tracks:grid @max-[28rem]/tracks:grid-cols-subgrid";

/** For a header cell that stays visible while stacked: `content-center` stands
 * in for the cell's `align-middle`, which a grid item ignores. */
export const STACKED_HEAD = "@max-[28rem]/tracks:content-center";
