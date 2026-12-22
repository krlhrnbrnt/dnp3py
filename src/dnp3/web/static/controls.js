import { formatValue } from "./view.js";

// Decisions behind the control buttons: which operations a point offers as quick buttons, which
// mode they use, and which result is a point's latest. No DOM here, so it runs under Node as well.

export const OPERATIONS = ["latch_on", "latch_off", "pulse_on", "pulse_off", "close", "trip"];

const KEY_TYPES = { crob: "binary_output", analog: "analog_output", octet_string: "octet_string" };

// Same format as the server's CommandResultRow.outstation, so results can be matched to the
// connection that is open.
export function outstationLabel(connection) {
  return `${connection.host}:${connection.port}/${connection.outstation_address}`;
}

export function controlKey(request) {
  return `${KEY_TYPES[request.kind]}:${request.index}`;
}

// Newest result per point among those sent to this outstation. Equal times go to the later
// entry, which is the one recorded last.
export function lastControls(controls, outstation) {
  const last = {};
  for (const result of controls) {
    if (result.outstation !== outstation) continue;
    const key = controlKey(result.request);
    if (!last[key] || result.time >= last[key].time) last[key] = result;
  }
  return last;
}

// A point's reports and the controls sent to it at this outstation, oldest first. A control
// recorded at the same time as a report goes first, since the report is what it caused.
export function pointTimeline(reports, controls, key, outstation) {
  const entries = [
    ...controls
      .filter((result) => result.outstation === outstation && controlKey(result.request) === key)
      .map((result) => ({ kind: "command", time: result.time, result })),
    ...reports.map((row) => ({ kind: "report", time: row.received, row })),
  ];
  return entries.sort((a, b) => a.time - b.time);
}

export function rememberOperation(recent, code) {
  return [code, ...recent.filter((other) => other !== code)].slice(0, 2);
}

// A profile that lists operations is authoritative. Without one, offer the last two different
// operations sent, topped up from the plain latch pair so a new point still gets two buttons. They
// come back in the fixed OPERATIONS order: the row redraws on every click, and buttons that changed
// places would turn a double click into the opposite operation.
export function quickOperations(point, recent) {
  const supported = point?.control_operations ?? [];
  if (supported.length) return OPERATIONS.filter((code) => supported.includes(code));
  const picked = [];
  for (const code of [...recent, "latch_on", "latch_off"]) {
    if (!picked.includes(code)) picked.push(code);
  }
  const offered = picked.slice(0, 2);
  return OPERATIONS.filter((code) => offered.includes(code));
}

// A profile allowing one mode fixes it; otherwise the select-before-operate checkbox decides.
export function quickMode(point, sboChecked) {
  const modes = point?.control_modes ?? [];
  if (modes.length === 1) return modes[0];
  return sboChecked ? "sbo" : "direct";
}

export const controlFailed = (result) => Boolean(result.error) || result.points.some((p) => p.status !== "SUCCESS");
export const pointStatus = (p) => (p.status === "SUCCESS" ? "success" : `${p.state} ${p.status}`);

// The status of the operated point: a control can answer for other points too.
export function outcomeText(result) {
  if (result.error) return result.error;
  const status = result.points.find((p) => p.index === result.request.index);
  return status ? pointStatus(status) : "";
}

// The value as the table shows it, so a 32-bit float is not offered back with its widening noise.
export function initialValue(row) {
  const value = row?.value;
  if (typeof value !== "number" || !Number.isFinite(value)) return 0;
  return Number(formatValue(value, row.group, row.variation));
}

const FLOAT32_MAX = 3.4028234663852886e38;

// The group 41 variation a typed value goes as: a whole number that fits a 32-bit integer (v1),
// else a 32-bit float (v3), else a 64-bit float (v4). A decimal point or exponent asks for a
// float even when the value is whole. These are the variations outstations most often accept.
export function autoVariation(text) {
  const value = Number(text);
  if (/^-?\d+$/.test(text.trim()) && value >= -(2 ** 31) && value <= 2 ** 31 - 1) return 1;
  return Math.abs(value) <= FLOAT32_MAX ? 3 : 4;
}
