const ON = ["true", "1", "yes", "on"];
const OFF = ["false", "0", "no", "off"];

/** Accepts the same spellings as fi-core's switches; an empty value counts as unset. */
export function readSwitch(value: string | undefined): boolean | undefined {
  const normalized = value?.trim().toLowerCase();
  if (!normalized) return undefined;
  if (ON.includes(normalized)) return true;
  if (OFF.includes(normalized)) return false;
  throw new Error("INVALID_BOOLEAN_ENV");
}

/** A hide switch with an unknown value hides, as in fi-core. */
export function readHideSwitch(value: string | undefined): boolean | undefined {
  try {
    return readSwitch(value);
  } catch {
    return true;
  }
}
