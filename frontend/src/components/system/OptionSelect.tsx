import type { ComponentProps } from "react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export interface SelectOption<V extends string | number> {
  value: V;
  label: string;
}

/**
 * THE dropdown: one choice from a flat list of text options. Every dropdown in
 * the app is this one, so they read as one family.
 *
 * Sizing: the trigger is as wide as its current choice, so a control in a
 * toolbar needs a width in `className` or its neighbours move when the choice
 * changes. `size` matches the row: "sm" is h-8, the default h-9 (as Input).
 *
 * Each option's `value` must be unique in the list.
 */
export function OptionSelect<V extends string | number>({
  options,
  value,
  onChange,
  ...trigger
}: Readonly<
  {
    options: readonly SelectOption<V>[];
    value: V;
    onChange: (value: V) => void;
  } & Pick<
    ComponentProps<typeof SelectTrigger>,
    "id" | "aria-label" | "className" | "disabled" | "size"
  >
>) {
  return (
    // Radix is given the option's POSITION, never its value: it reads the value
    // "" as "nothing chosen" and leaves the trigger blank, and three of these
    // lists have "" as a real choice.
    <Select
      value={String(options.findIndex((option) => option.value === value))}
      onValueChange={(position) => onChange(options[Number(position)].value)}
    >
      <SelectTrigger {...trigger}>
        <SelectValue />
      </SelectTrigger>
      {/* "popper" opens under the trigger, like the app's menus, and is the only
          position in which Radix reports the available width, which keeps a
          long option inside a 320px window. */}
      <SelectContent
        position="popper"
        align="start"
        className="max-w-(--radix-select-content-available-width) wrap-anywhere"
      >
        {/* No SelectGroup: without a SelectLabel it points at a label id that
            does not exist, and it adds no style.
            The key holds the LABEL because Radix reads an item's type-ahead text
            once, when it mounts: a re-search gives new labels under the same
            values, and typing would still match the old ones. It holds the value,
            not the position, so an option added above does not remount the row
            that has focus. */}
        {options.map((option, position) => (
          <SelectItem key={`${option.value}:${option.label}`} value={String(position)}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
