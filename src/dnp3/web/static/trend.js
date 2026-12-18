// Analysis behind the trend chart: where each report of one point sits in time, and which
// reports point at a missed event. No DOM here, so it runs under Node as well.

const NUMERIC_TYPES = new Set(["analog_input", "analog_output", "counter", "frozen_counter"]);

export function trendable(type) {
  return NUMERIC_TYPES.has(type);
}

function median(sorted) {
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// Reports come oldest first, in the order the master received them. Each becomes a point:
//   x       event time when the outstation stamped one, else the time the master received it
//   kind    "event" for event and unsolicited reports, "static" for static reads
//   delta   change from the previous report, or null for the first
//   lag     received minus event time in ms, or null without an event time
//   ref     the last value reported by an event (the first report's value before any event)
//   missed  a static report whose value left the deadband around ref with no event
//
// An outstation compares a point against the value of its last event, not its last static
// read, and an integrity poll reads events before static data. So a static value outside
// ref ± deadband that no event reported is a missed event. With no deadband given, every
// static change that no event reported is marked.
export function analyse(rows, deadband) {
  const band = deadband ?? 0;
  const points = [];
  let ref = null;
  let previous = null;
  let lastEvent = null;
  let minEventStep = null;
  let missed = 0;
  const lags = [];
  for (const row of rows) {
    if (typeof row.value !== "number") continue;
    const kind = row.source === "static" ? "static" : "event";
    const value = row.value;
    if (ref === null) ref = value;
    let isMissed = false;
    if (kind === "event") {
      if (lastEvent !== null && value !== lastEvent) {
        const step = Math.abs(value - lastEvent);
        minEventStep = minEventStep === null ? step : Math.min(minEventStep, step);
      }
      lastEvent = value;
      ref = value;
    } else if (previous !== null && value !== previous && Math.abs(value - ref) > band) {
      isMissed = true;
      missed += 1;
    }
    const lag = row.timestamp != null ? (row.received - row.timestamp) * 1000 : null;
    if (lag !== null) lags.push(lag);
    points.push({
      row,
      x: row.timestamp ?? row.received,
      value,
      kind,
      delta: previous === null ? null : value - previous,
      lag,
      ref,
      missed: isMissed,
    });
    previous = value;
  }
  // Stable sort: reports stamped with the same time keep their arrival order.
  points.sort((a, b) => a.x - b.x);
  lags.sort((a, b) => a - b);
  const lag = lags.length ? { min: lags[0], median: median(lags), max: lags[lags.length - 1] } : null;
  return { points, stats: { minEventStep, lag, missed } };
}

// Round tick values (1, 2 or 5 times a power of ten) strictly inside [low, high].
export function niceTicks(low, high, count) {
  if (!(high > low)) return [low];
  const rough = (high - low) / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough);
  const ticks = [];
  for (let tick = Math.ceil(low / step) * step; tick <= high; tick += step) {
    // Trim floating point noise such as 0.30000000000000004.
    ticks.push(Number(tick.toPrecision(12)));
  }
  return ticks;
}
