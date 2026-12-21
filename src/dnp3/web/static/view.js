// How the page shows point values, which points a filter keeps and how far apart frames are.
// No DOM here, so it runs under Node as well.

// Flags that mean a value cannot be taken at face value.
const BAD_FLAGS = new Set(["COMM_LOST", "REMOTE_FORCED", "LOCAL_FORCED", "OVER_RANGE", "REFERENCE_ERR", "RESTART"]);

export const badFlag = (flag) => BAD_FLAGS.has(flag);

// Analog input, analog input event, analog output status and analog output event variations
// that carry a 32-bit float.
const SINGLE_FLOAT = new Set(["30:5", "32:5", "32:7", "40:3", "42:5", "42:7"]);

// The server sends every float as a double, so a 32-bit float such as 12.3 arrives as
// 12.300000190734863. Shown with the fewest digits that still name the same 32-bit float, it
// reads as the outstation sent it; anything else keeps the full value.
export function formatValue(value, group, variation) {
  if (typeof value !== "number" || Number.isInteger(value) || !SINGLE_FLOAT.has(`${group}:${variation}`)) {
    return String(value);
  }
  const single = Math.fround(value);
  for (let digits = 1; digits <= 9; digits += 1) {
    const text = String(Number(value.toPrecision(digits)));
    if (Math.fround(Number(text)) === single) return text;
  }
  return String(value);
}

// A reported point needs a look when it is stale, carries a bad flag, or reported flags without
// ONLINE. A point reported in a variation without flags, such as g30v3, says nothing either way.
function problem(row) {
  if (row.stale || row.flags.some(badFlag)) return true;
  return row.flags.length > 0 && !row.flags.includes("ONLINE");
}

// Whether a point stays in the table under the point filter. `row` is the last report or null,
// `point` the profile entry or null.
export function pointShown(filter, row, point, profileLoaded) {
  switch (filter) {
    case "problems":
      return Boolean(row) && problem(row);
    case "missing":
      return !row && Boolean(point);
    case "extra":
      return Boolean(row) && !point && profileLoaded;
    default:
      return true;
  }
}

// Milliseconds since the frame before, or null when either entry is not a frame.
export function frameGap(previous, entry) {
  if (!previous || previous.kind !== "frame" || entry.kind !== "frame") return null;
  return (entry.time - previous.time) * 1000;
}

// The gap of each entry in a run; `before` is the last entry shown ahead of the run, if any.
export function frameGaps(entries, before) {
  let previous = before && before.kind === "frame" ? before : null;
  return entries.map((entry) => {
    const gap = frameGap(previous, entry);
    if (entry.kind === "frame") previous = entry;
    return gap;
  });
}

export function gapText(ms) {
  if (ms === null || ms === undefined) return "";
  if (ms < 1) return `+${ms.toFixed(1)} ms`;
  if (ms < 1000) return `+${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  return `+${seconds.toFixed(seconds < 10 ? 2 : 1)} s`;
}
