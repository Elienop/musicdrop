import { Badge } from "@/components/ui/badge";

/** YouTube Music's explicit mark: an "E" seen, "Explicit" heard. One definition
 * for the result rows and an album's track rows. */
export function ExplicitBadge() {
  return (
    <Badge variant="secondary">
      <span aria-hidden="true">E</span>
      <span className="sr-only">Explicit</span>
    </Badge>
  );
}
