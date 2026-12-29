import type { ComponentProps } from "react";

import {
  Select,
  SelectContent,
  SelectGroup,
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
    // lists have "" as a real choice. Two options with one value (two Plex
    // libraries of the same name) would also print the name twice.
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
        <SelectGroup>
          {options.map((option, position) => (
            <SelectItem key={option.value} value={String(position)}>
              {option.label}
            </SelectItem>
          ))}
        </SelectGroup>
      </SelectContent>
    </Select>
  );
}
