import { screen } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";

/**
 * Pick an option from an OptionSelect the way a mouse user does: press the
 * trigger, then the option. `userEvent.selectOptions` cannot drive it: the
 * trigger is a `<button role="combobox">` and the options exist only while the
 * list is open. The option lookup WAITS, so an option that arrives with a fetch
 * can be picked by a list opened before it.
 */
export async function pickOption(
  trigger: HTMLElement,
  name: string | RegExp,
  user: UserEvent = userEvent.setup(),
): Promise<void> {
  await user.click(trigger);
  await user.click(await screen.findByRole("option", { name }));
}
