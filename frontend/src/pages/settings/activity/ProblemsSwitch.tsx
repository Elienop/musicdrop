import { useId } from "react";

import { Switch } from "@/components/ui/switch";

/** "Problems only", the one filter both views of the Activity page have. */
export function ProblemsSwitch({
  checked,
  onChange,
}: Readonly<{ checked: boolean; onChange: (on: boolean) => void }>) {
  const id = useId();
  return (
    <div className="flex items-center gap-2">
      <Switch id={id} checked={checked} onCheckedChange={onChange} />
      <label htmlFor={id} className="text-sm">
        Problems only
      </label>
    </div>
  );
}
