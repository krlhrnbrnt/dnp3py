// Browser side of the dnp3py web master. The server owns all state; this file
// renders what it sends and sends user actions back. Everything that came from
// the outstation is inserted as text, never as markup.

import {
  autoVariation, controlFailed, controlKey, initialValue, lastControls, outcomeText, outstationLabel, pointStatus, quickMode, quickOperations,
  pointTimeline, rememberOperation,
} from "./controls.js";
import { analyse, niceTicks, trendable } from "./trend.js";
import { badFlag, formatValue, frameGaps, gapText, pointShown } from "./view.js";

const $ = (id) => document.getElementById(id);

const POINT_TABS = [
  ["binary_input", "Binary in"],
  ["double_bit", "Double-bit in"],
  ["binary_output", "Binary out"],
  ["analog_input", "Analog in"],
  ["analog_output", "Analog out"],
  ["counter", "Counters"],
  ["frozen_counter", "Frozen counters"],
  ["octet_string", "Octet strings"],
];
// Short names for the Point tab, which stays narrow while the bar under it names the point in full.
const POINT_SHORT = {
  binary_input: "BI", double_bit: "DBI", binary_output: "BO", analog_input: "AI",
  analog_output: "AO", counter: "CTR", frozen_counter: "FCTR", octet_string: "OS",
};
// Output point types, with the control kind the form and the server use for each.
const CONTROL_KINDS = { binary_output: "crob", analog_output: "analog", octet_string: "octet_string" };
const KIND_LABELS = { crob: "BO", analog: "AO", octet_string: "OS" };
// Labels as the writer's operation list shows them, so its quick buttons and the log read the same.
const optionLabels = (select) => Object.fromEntries([...select.options].map((option) => [option.value, option.textContent]));
const OPERATION_LABELS = optionLabels($("control-code"));
const VARIATION_LABELS = optionLabels($("control-variation"));
// The writer form moves between hosts, and clearing the points table can detach it with its row,
// where an id lookup no longer finds it.
const writerForm = $("writer");
const SCAN_KINDS = [
  ["integrity", "Integrity"],
  ["class1", "Class 1"],
  ["class2", "Class 2"],
  ["class3", "Class 3"],
  ["class123", "Class 1, 2, 3"],
  ["range", "Range"],
];
// IIN2 bits say a request was not carried out or the device is unwell.
const BAD_IIN = new Set([
  "DEVICE_TROUBLE", "NO_FUNC_CODE_SUPPORT", "OBJECT_UNKNOWN", "PARAMETER_ERROR",
  "EVENT_BUFFER_OVERFLOW", "ALREADY_EXECUTING", "CONFIG_CORRUPT",
]);
const MAX_LOG_ROWS = 5000;
// Matches the server's control log limit.
const MAX_CONTROLS = 200;
// Matches the server's per-point history limit.
const MAX_HISTORY = 1000;
const PAGE = 500;

const state = {
  ws: null,
  // Connection settings to send once the current link is down: the server refuses a connect
  // while a link is up, so a reconnect disconnects first.
  pendingConnect: null,
  // performance.now() at which the server's next automatic connect is due, or null.
  retryDue: null,
  status: { state: "offline", error: null, iin: [] },
  settings: null,
  scans: [],
  scansAt: 0,
  points: new Map(),
  profile: new Map(),
  // A loaded profile may list no points; then every reported point is extra.
  profileLoaded: false,
  tab: "analog_input",
  log: [],
  selected: null,
  paused: false,
  dir: "all",
  filter: "",
  search: "",
  // Point filter: "all", "problems", "missing" or "extra"; the last two need a profile.
  pointFilter: localStorage.getItem("point-filter") || "all",
  // Point whose history is open: { key, type, index, rows }, rows oldest first.
  history: null,
  // Every control result the server holds, oldest first.
  controls: [],
  // Newest result per point key among those sent to the configured outstation.
  lastControls: {},
  // Tab shown in the panel under the points: "point", "frames" or "commands".
  panelTab: localStorage.getItem("panel-tab") || "frames",
  // "table" or "trend"; numeric points only offer the trend.
  historyView: localStorage.getItem("history-view") === "trend" ? "trend" : "table",
  // Deadband typed in for a point, by point key; the master cannot read it from the outstation.
  deadbands: new Map(),
  // Points of the drawn trend, with their pixel positions, for hover and click.
  trend: null,
  loadingOlder: false,
  noOlder: false,
  // Requests sent and not yet done, by id: { label, button, op }. `op` names the output a control
  // went to, as { key, code }, so the writer can show it running.
  pending: new Map(),
  nextRequest: 1,
  // The last request that finished, shown in the bar until the next one starts: { label, ok }.
  lastDone: null,
};

// -- DOM helpers -------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function clock(seconds, withMillis = true) {
  if (seconds === null || seconds === undefined) return "";
  const date = new Date(seconds * 1000);
  const text = date.toLocaleTimeString([], { hour12: false });
  return withMillis ? `${text}.${String(date.getMilliseconds()).padStart(3, "0")}` : text;
}

function showBanner(message, kind = "error") {
  $("banner-text").textContent = message;
  $("banner").className = `banner ${kind === "error" ? "" : kind}`;
  $("banner").hidden = false;
}

// -- Socket ------------------------------------------------------------------

function send(message) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(message));
    return true;
  }
  showBanner("The page lost its connection to the server. It reconnects every 2 seconds.");
  return false;
}

// Send a request the server reports done, and show it as running until then: on its button when
// one stays in view, in the writer by `op`, and in the bar's activity note.
function request(message, label, { button = null, op = null } = {}) {
  const id = `r${state.nextRequest++}`;
  if (!send({ ...message, id })) return false;
  state.pending.set(id, { label, button, op });
  if (button) {
    button.classList.remove("done-ok", "done-failed");
    button.classList.add("busy");
    button.setAttribute("aria-busy", "true");
    button.disabled = true;
  }
  if (op && op.key === writerKey()) renderWriter();
  renderActivity();
  return true;
}

function finishRequest(id, ok) {
  const pending = state.pending.get(id);
  if (!pending) return;
  state.pending.delete(id);
  state.lastDone = { label: pending.label, ok };
  const { button, op } = pending;
  if (button) {
    button.classList.remove("busy");
    button.removeAttribute("aria-busy");
    button.disabled = linkDown(button);
    flashOutcome(button, ok);
  }
  if (op && op.key === writerKey()) {
    renderWriter();
    if (op.form) flashOutcome($("control-send"), ok);
  }
  renderActivity();
}

function flashOutcome(button, ok) {
  const cls = ok ? "done-ok" : "done-failed";
  button.classList.add(cls);
  setTimeout(() => button.classList.remove(cls), 1500);
}

function opPending(key, code) {
  return [...state.pending.values()].some(({ op }) => op && op.key === key && op.code === code);
}

function renderActivity() {
  const running = [...state.pending.values()];
  const note = $("activity");
  if (running.length) {
    const more = running.length > 1 ? ` +${running.length - 1}` : "";
    note.className = "activity running";
    note.textContent = `${running[0].label}…${more}`;
  } else if (state.lastDone) {
    note.className = `activity ${state.lastDone.ok ? "ok" : "failed"}`;
    note.textContent = `${state.lastDone.ok ? "✓" : "✗"} ${state.lastDone.label}`;
  } else {
    note.textContent = "";
  }
}

function openSocket() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${scheme}://${location.host}/ws`);
  state.ws = ws;
  ws.addEventListener("message", (event) => handle(JSON.parse(event.data)));
  ws.addEventListener("close", () => {
    state.pendingConnect = null;
    // A request whose answer was lost with the socket will never report done.
    for (const id of [...state.pending.keys()]) finishRequest(id, false);
    renderStatus({ state: "offline", error: "page disconnected from the server", iin: [] });
    setTimeout(openSocket, 2000);
  });
}

function handle(msg) {
  switch (msg.type) {
    case "snapshot":
      state.settings = msg.settings;
      fillConnectionForm(msg.settings.connection);
      renderStatus(msg.status);
      setScans(msg.scans);
      state.points = new Map(msg.points.map((row) => [key(row), row]));
      if (state.history) send({ type: "history", point_type: state.history.type, index: state.history.index });
      renderProfile(msg.profile);
      state.controls = msg.controls;
      renderControls();
      renderStats(msg.stats);
      state.log = [];
      state.noOlder = false;
      appendLog(msg.log, true);
      if (msg.warning) showBanner(msg.warning, "warning");
      else $("banner").hidden = true;
      break;
    case "status":
      renderStatus(msg.status);
      break;
    case "settings":
      state.settings = msg.settings;
      renderLinkSummary();
      // Last control marks and remembered operations belong to the configured outstation.
      renderControls();
      renderPoints();
      break;
    case "scans":
      setScans(msg.scans);
      break;
    case "points":
      updatePoints(msg.rows);
      break;
    case "log":
      appendLog(msg.entries, false);
      break;
    case "log_page":
      prependLog(msg.entries);
      break;
    case "log_cleared":
      state.log = [];
      state.selected = null;
      renderLog();
      clearDetail();
      break;
    case "frame":
      renderDetail(msg);
      break;
    case "notice":
      showBanner(msg.message, "notice");
      break;
    case "stats":
      renderStats(msg.stats);
      break;
    case "history":
      if (state.history && state.history.key === `${msg.point_type}:${msg.index}`) {
        state.history.rows = msg.rows;
        renderHistory();
      }
      break;
    case "done":
      finishRequest(msg.id, msg.ok);
      break;
    case "command_result":
      state.controls.push(msg.result);
      if (state.controls.length > MAX_CONTROLS) state.controls.splice(0, state.controls.length - MAX_CONTROLS);
      renderControls();
      break;
    case "control_log_cleared":
      state.controls = [];
      renderControls();
      break;
    case "error":
      showBanner(msg.message);
      // The table may show an edit the server refused; draw what the server holds.
      if (msg.request_type === "scans") renderScans();
      break;
    case "profile":
      renderProfile(msg.profile);
      // The log names points from the profile.
      renderControls();
      break;
    case "points_cleared":
      state.points.clear();
      if (state.history) {
        state.history.rows = [];
        renderHistory();
      }
      renderTabs();
      renderPoints();
      break;
  }
}

// -- Connection --------------------------------------------------------------

const CHECKS = [
  ["disable-unsolicited-on-startup", "disable_unsolicited_on_startup"],
  ["time-sync-on-startup", "time_sync_on_startup"],
  ["startup-integrity-poll", "startup_integrity_poll"],
  ["enable-unsolicited-on-startup", "enable_unsolicited_on_startup"],
  ["auto-reconnect", "auto_reconnect"],
];

function fillConnectionForm(c) {
  $("transport").value = c.transport;
  $("host").value = c.host;
  $("port").value = c.port;
  $("master-address").value = c.master_address;
  $("outstation-address").value = c.outstation_address;
  $("response-timeout").value = c.response_timeout;
  $("udp-local-port").value = c.udp_local_port;
  for (const [id, name] of CHECKS) $(id).checked = c[name];
  $("udp-local-port-label").hidden = c.transport !== "udp";
}

function readConnectionForm() {
  const connection = {
    transport: $("transport").value,
    host: $("host").value.trim(),
    port: Number($("port").value),
    master_address: Number($("master-address").value),
    outstation_address: Number($("outstation-address").value),
    response_timeout: Number($("response-timeout").value),
    udp_local_port: Number($("udp-local-port").value || 0),
  };
  for (const [id, name] of CHECKS) connection[name] = $(id).checked;
  return connection;
}

function renderLinkSummary() {
  const c = state.settings && state.settings.connection;
  $("link-summary").textContent = !c || state.status.state === "offline" ? ""
    : `${c.transport.toUpperCase()} ${c.host}:${c.port} · master ${c.master_address} → outstation ${c.outstation_address}`;
}

const LINK_BUTTONS = "[data-read], [data-action], #range-form button, #writer-quick button, #control-send, #point-rows .ops button";

// Buttons that send to the outstation wait for the link, and for their own request to finish.
function linkDown(button) {
  return state.status.state !== "online" || button.classList.contains("busy");
}

function renderStatus(status) {
  const wasOffline = state.status.state === "offline";
  state.status = status;
  state.retryDue = status.retry_in == null ? null : performance.now() + status.retry_in * 1000;
  const retrying = state.retryDue !== null;
  const label = { offline: "Offline", connecting: "Connecting", online: "Online" }[status.state];
  $("link-state").textContent = label;
  $("link-state").className = `state ${status.state}`;
  tickRetry();
  $("link-error").textContent = status.error ? status.error : "";
  $("link-error").title = status.error || "";
  // Offline, the connection form lies open in the bar; with a link up it folds into a popover.
  const offline = status.state === "offline";
  $("bar").classList.toggle("offline", offline);
  if (offline) $("connection").open = true;
  else if (wasOffline) $("connection").open = false;
  $("connect-button").textContent = offline ? "Connect" : "Reconnect";
  $("connect-cancel").hidden = offline;
  // While a retry waits, Disconnect stays offered to stop it.
  $("disconnect-button").hidden = offline && !retrying;
  $("disconnect-button").textContent = retrying ? "Stop retrying" : "Disconnect";
  renderLinkSummary();
  for (const button of document.querySelectorAll(LINK_BUTTONS)) button.disabled = linkDown(button);
  const online = status.state === "online";
  $("iin").replaceChildren(...status.iin.map((name) => h("span", { class: BAD_IIN.has(name) ? "bad" : "" }, name)));
  $("iin-label").hidden = status.iin.length === 0;
  $("restart-hint").hidden = !status.iin.includes("DEVICE_RESTART");
  // With no link, every value shown is only the last one known.
  $("points-table").classList.toggle("link-down", !online);
  $("points-table").title = online ? "" : "No link: values are the last ones received";
  if (offline && state.pendingConnect) {
    const connection = state.pendingConnect;
    state.pendingConnect = null;
    send({ type: "connect", connection });
  }
}

// The server sends the seconds left when the status changes; the page counts down from there.
function tickRetry() {
  if (state.retryDue === null) return;
  const left = Math.max(0, Math.ceil((state.retryDue - performance.now()) / 1000));
  $("link-state").textContent = `Retry in ${left} s`;
}
setInterval(tickRetry, 500);

$("transport").addEventListener("change", () => {
  $("udp-local-port-label").hidden = $("transport").value !== "udp";
});

$("connect-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const connection = readConnectionForm();
  if (state.status.state === "offline") {
    send({ type: "connect", connection });
  } else {
    state.pendingConnect = connection;
    send({ type: "disconnect" });
  }
  closeMenus();
});

$("connect-cancel").addEventListener("click", () => {
  if (state.settings) fillConnectionForm(state.settings.connection);
  closeMenus();
});

$("disconnect-button").addEventListener("click", () => {
  state.pendingConnect = null;
  send({ type: "disconnect" });
});

// -- Menus -------------------------------------------------------------------

// Menus are <details> elements. Opening one closes the others; a click outside, Escape or
// picking an item closes it. The connection form stays open while offline.
function closeMenus(keep = null) {
  for (const menu of document.querySelectorAll("details.menu[open]")) {
    if (menu === keep || (menu.id === "connection" && state.status.state === "offline")) continue;
    menu.open = false;
  }
}

// Found on the path as dispatched: the writer's quick buttons are replaced before the click
// reaches the document, and a detached target is in no menu.
document.addEventListener("click", (event) => closeMenus(event.composedPath().find((el) => el.matches?.("details.menu"))));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeMenus();
    closeWriter();
  }
});
for (const item of document.querySelectorAll("details.menu .item")) item.addEventListener("click", () => closeMenus());

// -- Reads and actions -------------------------------------------------------

// A menu item closes with its menu, so only the bar's activity note shows its progress.
const inMenu = (button) => button.closest("details.menu") !== null;

for (const button of document.querySelectorAll("[data-read]")) {
  button.addEventListener("click", () => {
    const which = button.dataset.read;
    const message = which === "integrity" ? { type: "read", kind: "integrity" }
      : { type: "read", kind: "class", [`class_${which.slice(-1)}`]: true };
    request(message, button.textContent.trim(), { button: inMenu(button) ? null : button });
  });
}

for (const button of document.querySelectorAll("[data-action]")) {
  button.addEventListener("click", () => {
    // Restarts interrupt the outstation, so they ask first.
    if (button.dataset.confirm && !confirm(button.dataset.confirm)) return;
    request({ type: "action", name: button.dataset.action }, button.firstChild.textContent.trim());
  });
}

$("range-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const range = `g${$("range-group").value}v${$("range-variation").value} ${$("range-start").value}–${$("range-stop").value}`;
  request({
    type: "read",
    kind: "range",
    group: Number($("range-group").value),
    variation: Number($("range-variation").value),
    start: Number($("range-start").value),
    stop: Number($("range-stop").value),
  }, `Read ${range}`);
});

// -- Communication statistics ------------------------------------------------

// [field, label, counts a problem]; a null field starts a new group headed by the label.
const STATS_ROWS = [
  [null, "Link"],
  ["connects", "Connects"],
  ["link_drops", "Link drops", true],
  ["frames_sent", "Frames sent"],
  ["frames_received", "Frames received"],
  ["bad_frames", "Bad frames", true],
  [null, "Application"],
  ["requests", "Requests"],
  ["responses", "Responses"],
  ["unsolicited", "Unsolicited responses"],
  ["confirms_sent", "Confirms sent"],
  ["timeouts", "Timeouts", true],
  ["refused", "Refused requests", true],
  ["malformed", "Malformed fragments", true],
  [null, "Response time, ms"],
  ["response_ms_last", "Last"],
  ["response_ms_min", "Min"],
  ["response_ms_avg", "Average"],
  ["response_ms_max", "Max"],
];

const statValue = (value) => (value === null ? "—" : Number.isInteger(value) ? String(value) : value.toFixed(1));

function renderStats(stats) {
  $("stats-rows").replaceChildren(...STATS_ROWS.map(([field, label, problem]) => (field === null
    ? h("tr", { class: "group" }, h("td", { class: "sec", colspan: "2" }, label))
    : h("tr", {},
      h("td", {}, label),
      h("td", { class: `r ${problem && stats[field] ? "bad" : ""}` }, statValue(stats[field]))))));
  $("stats-since").textContent = `Since ${new Date(stats.since * 1000).toLocaleString([], { hour12: false })}`;
  const problems = STATS_ROWS.filter(([field, , problem]) => problem && stats[field]);
  $("stats-summary").textContent = problems.map(([field, label]) => `${stats[field]} ${label.toLowerCase()}`).join(", ");
}

$("stats-reset").addEventListener("click", () => send({ type: "stats_reset" }));

// -- Scans -------------------------------------------------------------------

function setScans(scans) {
  state.scans = scans;
  state.scansAt = performance.now();
  renderScans();
}

function scanList() {
  return state.scans.map((s) => ({
    id: s.id, kind: s.kind, interval: s.interval, enabled: s.enabled,
    group: s.group, variation: s.variation, start: s.start, stop: s.stop,
  }));
}

function editScan(index, change) {
  const scans = scanList();
  const scan = { ...scans[index], ...change };
  // A range read needs a real group; group 0 is the server's "unset".
  if (scan.kind === "range" && !(scan.group >= 1)) scan.group = 1;
  scans[index] = scan;
  send({ type: "scans", scans });
}

function numberCell(value, min, max, onChange, cls = "num5") {
  return h("input", {
    type: "number", min, max, value, class: cls,
    onchange: (event) => onChange(Number(event.target.value)),
  });
}

function renderScans() {
  const rows = state.scans.map((scan, index) => {
    const kind = h("select", { onchange: (e) => editScan(index, { kind: e.target.value }) },
      SCAN_KINDS.map(([value, label]) => h("option", { value, selected: value === scan.kind }, label)));
    const read = [kind];
    if (scan.kind === "range") {
      read.push(
        " g", numberCell(scan.group || 1, 1, 255, (v) => editScan(index, { group: v }), "num3"),
        " v", numberCell(scan.variation, 0, 255, (v) => editScan(index, { variation: v }), "num3"),
        " ", numberCell(scan.start, 0, 65535, (v) => editScan(index, { start: v })),
        "–", numberCell(scan.stop, 0, 65535, (v) => editScan(index, { stop: v })),
      );
    }
    return h("tr", {},
      h("td", {}, scan.id),
      h("td", {}, read),
      h("td", {}, numberCell(scan.interval, 1, 86400, (v) => editScan(index, { interval: v }))),
      h("td", {}, h("input", { type: "checkbox", checked: scan.enabled, "aria-label": `Run ${scan.id}`,
        onchange: (e) => editScan(index, { enabled: e.target.checked }) })),
      h("td", { class: "countdown", "data-due": scan.due_in ?? "" }, ""),
      h("td", {}, clock(scan.last_run, false)),
      h("td", { class: scan.running ? "running" : "" },
        scan.running ? "running" : (scan.last_result ?? "")),
      h("td", {},
        h("button", { type: "button", class: "quiet", disabled: state.status.state !== "online",
          onclick: () => send({ type: "scan_now", id: scan.id }) }, "Run now"),
        h("button", { type: "button", class: "quiet", onclick: () => {
          const scans = scanList();
          scans.splice(index, 1);
          send({ type: "scans", scans });
        } }, "Remove")),
    );
  });
  $("scan-rows").replaceChildren(...rows);
  tickCountdowns();
}

function tickCountdowns() {
  const elapsed = (performance.now() - state.scansAt) / 1000;
  const left = (due) => `${Math.max(0, due - elapsed).toFixed(0)} s`;
  for (const cell of document.querySelectorAll("#scan-rows .countdown")) {
    const due = cell.dataset.due;
    cell.textContent = due === "" ? "" : left(Number(due));
  }
  const on = state.scans.filter((s) => s.enabled);
  const due = on.map((s) => s.due_in).filter((d) => d !== null && d !== undefined);
  $("scan-summary").textContent = !state.scans.length ? "none"
    : `${on.length} of ${state.scans.length} on${due.length ? ` · next in ${left(Math.min(...due))}` : ""}`;
}
setInterval(tickCountdowns, 1000);

$("scan-add").addEventListener("click", () => {
  const ids = new Set(state.scans.map((s) => s.id));
  let n = 1;
  while (ids.has(`scan-${n}`)) n += 1;
  send({ type: "scans", scans: [...scanList(), { id: `scan-${n}`, kind: "class123", interval: 10, enabled: false }] });
});

// -- Points ------------------------------------------------------------------

const key = (row) => `${row.type}:${row.index}`;
const MAX_PROFILE_BYTES = 10000000;

// A point matches when the point filter keeps it and its index, profile name or description
// contains the search text.
function matches(k, index) {
  const point = state.profile.get(k);
  if (!pointShown(state.pointFilter, state.points.get(k) ?? null, point ?? null, state.profileLoaded)) return false;
  if (!state.search) return true;
  const text = point ? `${index}
${point.name}
${point.description}` : String(index);
  return text.toLowerCase().includes(state.search);
}

// Keys of a tab's rows that match the search: every profile point plus every reported point, by index.
function tabKeys(type) {
  const indexes = new Map();
  for (const [k, point] of state.profile) if (point.type === type) indexes.set(k, point.index);
  for (const [k, row] of state.points) if (row.type === type) indexes.set(k, row.index);
  return [...indexes].filter(([k, index]) => matches(k, index)).sort((a, b) => a[1] - b[1]).map(([k]) => k);
}

function tabCounts(type) {
  let missing = 0;
  let extra = 0;
  for (const [k, point] of state.profile) {
    if (point.type === type && !state.points.has(k) && matches(k, point.index)) missing += 1;
  }
  if (state.profileLoaded) {
    for (const [k, row] of state.points) {
      if (row.type === type && !state.profile.has(k) && matches(k, row.index)) extra += 1;
    }
  }
  return { total: tabKeys(type).length, missing, extra };
}

const hasScaling = (point) => point && (point.scale_factor !== null || point.scale_offset !== null);

function scaled(row, point) {
  if (!row || !hasScaling(point) || typeof row.value !== "number") return "";
  // Scale the value as shown, so a 32-bit float's widening noise is not scaled up with it.
  const shown = Number(formatValue(row.value, row.group, row.variation));
  const value = shown * (point.scale_factor ?? 1) + (point.scale_offset ?? 0);
  // Trim binary floating point noise such as 0.30000000000000004.
  return String(Number(value.toPrecision(12)));
}

// A shortened value keeps the value as received in its tooltip.
function valueCell(row, ...extra) {
  if (!row) return h("td", { class: "r" }, "—");
  const text = formatValue(row.value, row.group, row.variation);
  const full = String(row.value);
  return h("td", { class: "r", title: text === full ? null : `Received as ${full}` }, text, ...extra);
}

function stateName(row, point) {
  if (!row || !point || typeof row.value !== "boolean") return "";
  return row.value ? point.state1 : point.state0;
}

// With a profile, a tab shows reported/expected profile points and +N for points the profile lacks.
// Each is one short figure so that a profile with many unreported points keeps the strip on one row.
function renderTabs() {
  $("point-tabs").replaceChildren(...POINT_TABS.map(([type, label]) => {
    const counts = tabCounts(type);
    const expected = counts.total - counts.extra;
    const reported = expected - counts.missing;
    // Under a filter the reported/expected figures would count only what it keeps, so show the row count.
    const figures = state.profileLoaded && state.pointFilter === "all"
      ? [h("span", { class: counts.missing ? "count missing-count" : "count" }, `${reported}/${expected}`),
        counts.extra ? h("span", { class: "count extra-count" }, `+${counts.extra}`) : ""]
      : [h("span", { class: "count" }, counts.total)];
    return h("button", {
      type: "button", role: "tab", "aria-selected": String(type === state.tab),
      title: state.profileLoaded && state.pointFilter === "all"
        ? `${expected} in profile, ${reported} reported, ${counts.missing} missing, ${counts.extra} not in profile`
        : null,
      onclick: () => { state.tab = type; renderTabs(); renderPoints(); },
    }, label, ...figures);
  }));
}

function pointRow(k, flash) {
  const row = state.points.get(k);
  const point = state.profile.get(k);
  const { type, index } = row || point;
  const output = type === "binary_output" || type === "analog_output";
  const pickable = output || row !== undefined;
  const extra = row !== undefined && point === undefined && state.profileLoaded;
  const selected = state.history && state.history.key === k;
  const stale = row !== undefined && row.stale;
  const classes = [
    pickable && "pick", flash && "flash", !row && "missing", extra && "extra", selected && "selected", stale && "stale",
  ].filter(Boolean);
  const named = stateName(row, point);
  // Opening the writer must not pick the row: the selected point and the panel tab stay as they are.
  const toggleWriter = (event) => {
    event.stopPropagation();
    if (state.writer?.host === "row" && writerKey() === k) closeWriter();
    else openWriter(type, index, "row");
  };
  const ops = CONTROL_KINDS[type]
    ? [h("button", { type: "button", class: "write", disabled: state.status.state !== "online", onclick: toggleWriter },
      "Write…"), lastMark(k)]
    : "";
  return h("tr", { class: classes.join(" "), "data-key": k,
    title: stale ? "Stale: the last integrity poll did not report this point" : null,
    onclick: () => pickable && pickPoint({ type, index, frame: row ? row.frame : null }) },
    h("td", { class: "r" }, index),
    h("td", { class: "profile-col", title: point ? point.description || null : null },
      point ? point.name : extra ? "not in profile" : ""),
    valueCell(row, named ? h("span", { class: "state" }, ` ${named}`) : ""),
    h("td", { class: "r scaled" }, scaled(row, point)),
    h("td", { class: "op-col ops" }, ops),
    h("td", { class: "profile-col" }, point ? point.units : ""),
    h("td", {}, row ? row.flags.map((flag, i) =>
      [i ? " " : "", h("span", { class: badFlag(flag) ? "bad-flag" : "" }, flag)]) : ""),
    h("td", { title: row ? row.timestamp_quality : null }, row && row.timestamp ? clock(row.timestamp) : ""),
    h("td", {}, row ? row.source : ""),
    h("td", {}, row && row.group ? `g${row.group}v${row.variation}` : ""),
  );
}

// Keyboard focus on a row button survives the row being drawn again.
function redrawRow(k, flash = false) {
  const old = $("point-rows").querySelector(`tr[data-key="${CSS.escape(k)}"]`);
  if (!old) return;
  const focused = old.contains(document.activeElement) ? document.activeElement.textContent : null;
  const row = pointRow(k, flash);
  old.replaceWith(row);
  if (focused !== null) [...row.querySelectorAll("button")].find((button) => button.textContent === focused)?.focus();
  placeWriter();
}

function renderPoints() {
  const keys = tabKeys(state.tab);
  const rows = keys.map((k) => pointRow(k, false));
  const tbody = $("point-rows");
  const box = tbody.querySelector("tr.writer-row");
  const at = state.writer?.host === "row" ? keys.indexOf(writerKey()) : -1;
  if (box && at >= 0) {
    // Rows go in around the writer, which stays put: moving it would take focus from a field being typed in.
    for (const child of [...tbody.children]) if (child !== box) child.remove();
    box.before(...rows.slice(0, at + 1));
    box.after(...rows.slice(at + 1));
  } else {
    tbody.replaceChildren(...rows);
  }
  placeWriter();
  $("points-table").classList.toggle("no-ops", !Object.hasOwn(CONTROL_KINDS, state.tab));
  const scaledTab = [...state.profile.values()].some((point) => point.type === state.tab && hasScaling(point));
  $("points-table").classList.toggle("no-scaled", !scaledTab);
  $("points-table").classList.toggle("no-profile", !state.profileLoaded);
  $("points-empty").hidden = state.points.size > 0 || state.profile.size > 0;
  $("points-no-match").hidden = (!state.search && state.pointFilter === "all") || keys.length > 0
    || !$("points-empty").hidden;
}

// Up and down step through the rows a click would pick and act as that click: the history and
// the selected frame follow.
function stepPoint(offset) {
  const rows = [...$("point-rows").querySelectorAll("tr.pick")];
  if (!rows.length) return;
  const at = rows.findIndex((tr) => tr.classList.contains("selected"));
  const next = at < 0 ? (offset > 0 ? 0 : rows.length - 1) : at + offset;
  if (next < 0 || next >= rows.length) return;
  rows[next].click();
  rows[next].scrollIntoView({ block: "nearest" });
}

$("points-scroll").addEventListener("keydown", (event) => {
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  // Up and down in a writer field change its value, not the selected point.
  if (event.target.closest("#writer")) return;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  stepPoint(event.key === "ArrowDown" ? 1 : -1);
});

// "Not reported" and "Not in profile" compare against a profile, so they need one loaded.
function renderPointFilter() {
  const options = [...$("point-filter").options];
  const needsProfile = (value) => value === "missing" || value === "extra";
  for (const option of options) option.disabled = !state.profileLoaded && needsProfile(option.value);
  const known = options.some((option) => option.value === state.pointFilter);
  if (!known || (!state.profileLoaded && needsProfile(state.pointFilter))) state.pointFilter = "all";
  $("point-filter").value = state.pointFilter;
  $("point-filter").classList.toggle("active", state.pointFilter !== "all");
}

$("point-filter").addEventListener("change", () => {
  state.pointFilter = $("point-filter").value;
  localStorage.setItem("point-filter", state.pointFilter);
  renderPointFilter();
  renderTabs();
  renderPoints();
});

$("point-search").addEventListener("input", () => {
  state.search = $("point-search").value.trim().toLowerCase();
  renderTabs();
  renderPoints();
});

function updatePoints(rows) {
  let newRows = false;
  appendHistory(rows);
  for (const row of rows) {
    if (!state.points.has(key(row)) && !state.profile.has(key(row))) newRows = true;
    state.points.set(key(row), row);
  }
  renderTabs();
  // A report can move a point into or out of the filter.
  if (newRows || state.pointFilter !== "all") {
    renderPoints();
    return;
  }
  for (const row of rows) {
    if (row.type === state.tab) redrawRow(key(row), row.changed);
  }
}

function renderProfile(profile) {
  state.profile = new Map(profile ? profile.points.map((point) => [key(point), point]) : []);
  state.profileLoaded = Boolean(profile);
  $("profile-name").textContent = profile ? profile.source : "";
  $("profile-name").title = profile ? `${profile.source}: ${profile.points.length} points` : "";
  $("profile-clear").hidden = !profile;
  $("profile-load").textContent = profile ? "Change profile" : "Load profile";
  renderPointFilter();
  renderWriter();
  renderTabs();
  renderPoints();
}

$("profile-load").addEventListener("click", () => $("profile-file").click());

$("profile-file").addEventListener("change", async () => {
  const input = $("profile-file");
  const file = input.files[0];
  // Clearing the input lets the same file be picked again after it changes on disk.
  input.value = "";
  if (!file) return;
  if (file.size > MAX_PROFILE_BYTES) {
    showBanner(`${file.name} is larger than 10 MB, too large for a device profile.`);
    return;
  }
  // Send the raw bytes so the server reads the file's own encoding declaration.
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  send({ type: "profile_load", name: file.name, data: btoa(binary) });
});

$("profile-clear").addEventListener("click", () => send({ type: "profile_clear" }));

function openHistory(type, index) {
  const k = `${type}:${index}`;
  if (!state.history || state.history.key !== k) {
    state.history = { key: k, type, index, rows: [] };
    $("trend-deadband").value = state.deadbands.get(k) ?? "";
    send({ type: "history", point_type: type, index });
  }
  for (const tr of $("point-rows").querySelectorAll("tr.selected")) tr.classList.remove("selected");
  const tr = $("point-rows").querySelector(`tr[data-key="${CSS.escape(k)}"]`);
  if (tr) tr.classList.add("selected");
  renderHistory();
}

function closeHistory() {
  state.history = null;
  state.trend = null;
  for (const tr of $("point-rows").querySelectorAll("tr.selected")) tr.classList.remove("selected");
  renderHistory();
}

$("point-close").addEventListener("click", () => {
  closeHistory();
  $("tab-point").focus();
});
$("tab-point").addEventListener("keydown", (event) => {
  if (event.key !== "Delete") return;
  event.preventDefault();
  closeHistory();
});

// A stale mark repeats the last report with stale set; only fresh reports join the history.
function appendHistory(rows) {
  if (!state.history) return;
  const fresh = rows.filter((row) => key(row) === state.history.key && !row.stale);
  if (!fresh.length) return;
  state.history.rows.push(...fresh);
  if (state.history.rows.length > MAX_HISTORY) state.history.rows.splice(0, state.history.rows.length - MAX_HISTORY);
  renderHistory();
}

function historyRow(row) {
  return h("tr", { class: row.frame !== null ? "pick" : "", onclick: () => row.frame !== null && showFrame(row.frame) },
    h("td", {}, clock(row.received)),
    valueCell(row),
    h("td", {}, row.flags.map((flag, i) =>
      [i ? " " : "", h("span", { class: badFlag(flag) ? "bad-flag" : "" }, flag)])),
    h("td", { title: row.timestamp_quality }, row.timestamp ? clock(row.timestamp) : ""),
    h("td", {}, row.source),
    h("td", {}, row.group ? `g${row.group}v${row.variation}` : ""),
    h("td", { class: "r" }, row.frame ?? ""),
  );
}

// The point's latest value as the table shows it, with its units, state name and flags.
function pointValueText(k) {
  const row = state.points.get(k);
  if (!row) return "not reported";
  const point = state.profile.get(k);
  const value = formatValue(row.value, row.group, row.variation);
  const named = stateName(row, point);
  const units = point && point.units ? ` ${point.units}` : "";
  return [`${value}${units}`, named && `(${named})`, row.flags.join(" ")].filter(Boolean).join(" ");
}

const countOf = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// Reports of the open point, newest first, with the controls sent to it at this outstation among
// them. The trend draws reports only.
function renderHistory() {
  const history = state.history;
  $("point-tools").hidden = !history || state.panelTab !== "point";
  $("point-chip").hidden = !history;
  $("point-none").hidden = Boolean(history);
  if (!history) {
    $("history-table").hidden = true;
    $("trend").hidden = true;
    return;
  }
  const label = POINT_TABS.find(([type]) => type === history.type)[1];
  const point = state.profile.get(history.key);
  $("point-chip").textContent = `${POINT_SHORT[history.type]} ${history.index}`;
  $("point-kind").textContent = `${label} ${history.index}`;
  $("point-name").textContent = point ? point.name : "";
  $("point-value").textContent = pointValueText(history.key);
  const here = state.settings ? outstationLabel(state.settings.connection) : null;
  const timeline = pointTimeline(history.rows, state.controls, history.key, here);
  const commands = timeline.length - history.rows.length;
  $("history-count").textContent = [
    history.rows.length && countOf(history.rows.length, "report"),
    commands && countOf(commands, "command"),
  ].filter(Boolean).join(", ");
  $("history-csv").href = `/download/history.csv?type=${encodeURIComponent(history.type)}&index=${history.index}`;
  const canTrend = trendable(history.type);
  const trend = canTrend && state.historyView === "trend";
  $("history-view").hidden = !canTrend;
  $("history-table").hidden = trend;
  $("trend").hidden = !trend;
  if (trend) {
    renderTrend();
    return;
  }
  state.trend = null;
  $("history-rows").replaceChildren(...timeline.reverse().map((entry) =>
    entry.kind === "command" ? commandRow(entry.result) : historyRow(entry.row)));
  $("history-empty").hidden = timeline.length > 0;
}

for (const radio of document.querySelectorAll('input[name="history-view"]')) {
  radio.checked = radio.value === state.historyView;
  radio.addEventListener("change", () => {
    state.historyView = radio.value;
    localStorage.setItem("history-view", radio.value);
    renderHistory();
  });
}

$("trend-deadband").addEventListener("input", () => {
  if (!state.history) return;
  const value = $("trend-deadband").valueAsNumber;
  if (Number.isFinite(value) && value >= 0) state.deadbands.set(state.history.key, value);
  else state.deadbands.delete(state.history.key);
  renderTrend();
});

// -- Trend -------------------------------------------------------------------

const SVG_NS = "http://www.w3.org/2000/svg";

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value !== undefined && value !== null) node.setAttribute(name, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const short = (value) => String(Number(value.toPrecision(6)));
const signed = (value) => (value > 0 ? `+${short(value)}` : short(value));

// Time tick spacings in seconds; the chart takes the smallest that keeps labels apart.
const TIME_STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 43200, 86400];

function timeTicks(low, high, width) {
  const span = high - low;
  const step = TIME_STEPS.find((s) => span / s <= width / 90) ?? TIME_STEPS[TIME_STEPS.length - 1];
  const ticks = [];
  for (let t = Math.ceil(low / step) * step; t <= high; t += step) ticks.push(t);
  return { ticks, millis: step < 1 };
}

function renderTrendStats(stats, count) {
  const parts = [`${count} reports`];
  if (stats.minEventStep !== null) parts.push(`smallest event change ${short(stats.minEventStep)}`);
  if (stats.lag) {
    const ms = (v) => Math.round(v);
    parts.push(`lag ${ms(stats.lag.min)}…${ms(stats.lag.max)} ms, median ${ms(stats.lag.median)}`);
  }
  const missed = stats.missed
    ? h("span", { class: "bad" }, ` · ${stats.missed} change${stats.missed === 1 ? "" : "s"} with no event`)
    : "";
  $("trend-stats").replaceChildren(parts.join(" · "), missed);
}

// One panel: a y scale over [low, high] mapped onto [top, bottom] pixels, with its gridlines.
function yPanel(low, high, top, bottom) {
  if (!(high > low)) {
    const pad = Math.abs(low) * 0.1 || 1;
    low -= pad;
    high += pad;
  }
  const pad = (high - low) * 0.08;
  low -= pad;
  high += pad;
  const y = (v) => bottom - ((v - low) / (high - low)) * (bottom - top);
  const ticks = niceTicks(low, high, Math.max(2, Math.floor((bottom - top) / 36)));
  return { y, ticks, top, bottom };
}

function renderTrend() {
  const history = state.history;
  const box = $("trend-chart");
  const tip = $("trend-tip");
  tip.hidden = true;
  const deadband = state.deadbands.get(history.key) ?? null;
  const { points, stats } = analyse(history.rows, deadband);
  renderTrendStats(stats, points.length);
  $("trend-band-key").hidden = deadband === null;
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (!points.length) {
    state.trend = null;
    box.replaceChildren(h("p", { class: "empty" }, "No reports of this point yet."), tip);
    return;
  }
  if (width < 80 || height < 60) {
    state.trend = null;
    box.replaceChildren(tip);
    return;
  }

  // Panels: value on top; below it the receipt lag of reports carrying an event time.
  const hasLag = points.some((p) => p.lag !== null) && height >= 170;
  const top = 18;
  const bottom = height - 22;
  const gap = 26;
  const valueBottom = hasLag ? top + (bottom - top - gap) * 0.68 : bottom;
  const lagTop = valueBottom + gap;

  const values = points.map((p) => p.value);
  if (deadband !== null) for (const p of points) values.push(p.ref - deadband, p.ref + deadband);
  const valuePanel = yPanel(Math.min(...values), Math.max(...values), top, valueBottom);
  const lags = points.filter((p) => p.lag !== null).map((p) => p.lag);
  const lagPanel = hasLag ? yPanel(Math.min(0, ...lags), Math.max(0, ...lags), lagTop, bottom) : null;

  const tickLabels = [...valuePanel.ticks.map(short), ...(lagPanel ? lagPanel.ticks.map(short) : [])];
  const left = Math.max(...tickLabels.map((t) => t.length), 1) * 7 + 16;
  const right = width - 14;

  let x0 = points[0].x;
  let x1 = points[points.length - 1].x;
  if (x1 - x0 < 0.5) {
    x0 -= 5;
    x1 += 5;
  } else {
    const pad = (x1 - x0) * 0.02;
    x0 -= pad;
    x1 += pad;
  }
  const x = (t) => left + ((t - x0) / (x1 - x0)) * (right - left);
  for (const p of points) {
    p.px = x(p.x);
    p.py = valuePanel.y(p.value);
    p.ly = lagPanel && p.lag !== null ? lagPanel.y(p.lag) : null;
  }

  const layers = [];
  const { ticks: times, millis } = timeTicks(x0, x1, right - left);
  // Labels centred on a tick near either end would be clipped.
  for (const t of times.filter((t) => x(t) > left + 30 && x(t) < right - 30)) {
    layers.push(svg("line", { class: "grid-line", x1: x(t), x2: x(t), y1: top, y2: bottom }));
    layers.push(svg("text", { class: "tick", x: x(t), y: height - 6, "text-anchor": "middle" }, clock(t, millis)));
  }
  const drawPanel = (panel, title) => {
    for (const v of panel.ticks) {
      layers.push(svg("line", { class: "grid-line", x1: left, x2: right, y1: panel.y(v), y2: panel.y(v) }));
      layers.push(svg("text", { class: "tick", x: left - 6, y: panel.y(v) + 4, "text-anchor": "end" }, short(v)));
    }
    layers.push(svg("line", { class: "axis-line", x1: left, x2: right, y1: panel.bottom, y2: panel.bottom }));
    layers.push(svg("text", { class: "panel-title", x: left, y: panel.top - 6 }, title));
  };
  const point = state.profile.get(history.key);
  drawPanel(valuePanel, point && point.units ? `VALUE, ${point.units}` : "VALUE");
  if (lagPanel) drawPanel(lagPanel, "RECEIVED − EVENT TIME, MS");

  // Deadband: the band an event value opens, until the next event moves it.
  if (deadband !== null) {
    for (let i = 0; i < points.length; i += 1) {
      const p = points[i];
      const until = i + 1 < points.length ? points[i + 1].px : right;
      if (until <= p.px) continue;
      const yTop = valuePanel.y(p.ref + deadband);
      layers.push(svg("rect", {
        class: "band", x: p.px, width: until - p.px, y: yTop, height: Math.max(1, valuePanel.y(p.ref - deadband) - yTop),
      }));
    }
  }

  // A value holds until the next report, so the line steps rather than slopes.
  let path = `M${points[0].px},${points[0].py}`;
  for (const p of points.slice(1)) path += `H${p.px}V${p.py}`;
  layers.push(svg("path", { class: "step", d: `${path}H${right}` }));

  const order = { static: 0, event: 1 };
  for (const p of [...points].sort((a, b) => (a.missed - b.missed) || (order[a.kind] - order[b.kind]))) {
    layers.push(p.missed
      ? svg("path", { class: "mark missed", d: `M${p.px} ${p.py - 6}l6 6-6 6-6-6Z` })
      : svg("circle", { class: `mark ${p.kind}`, cx: p.px, cy: p.py, r: 4 }));
  }
  if (lagPanel) {
    for (const p of points) if (p.ly !== null) layers.push(svg("circle", { class: "mark lag", cx: p.px, cy: p.ly, r: 3.5 }));
  }

  const crosshair = svg("line", { class: "crosshair", y1: top, y2: bottom, visibility: "hidden" });
  const focus = svg("circle", { class: "focus", r: 7, visibility: "hidden" });
  const lagFocus = svg("circle", { class: "focus", r: 6, visibility: "hidden" });
  const hit = svg("rect", { class: "hit", x: left, y: 0, width: right - left + 8, height });
  layers.push(crosshair, focus, lagFocus, hit);

  state.trend = { points, crosshair, focus, lagFocus, deadband, width };
  hit.addEventListener("pointermove", (event) => hoverTrend(event.clientX - box.getBoundingClientRect().left));
  hit.addEventListener("pointerleave", () => hoverTrend(null));
  hit.addEventListener("click", (event) => {
    const p = nearestTrendPoint(event.clientX - box.getBoundingClientRect().left);
    if (p && p.row.frame !== null) showFrame(p.row.frame);
  });
  box.replaceChildren(svg("svg", { width, height, role: "img", "aria-label": "Trend of the point's reports" }, layers), tip);
}

function nearestTrendPoint(px) {
  if (!state.trend) return null;
  let best = null;
  for (const p of state.trend.points) if (!best || Math.abs(p.px - px) < Math.abs(best.px - px)) best = p;
  return best;
}

function hoverTrend(px) {
  const trend = state.trend;
  const tip = $("trend-tip");
  const p = px === null ? null : nearestTrendPoint(px);
  const show = (node, on) => node.setAttribute("visibility", on ? "visible" : "hidden");
  if (!p) {
    tip.hidden = true;
    for (const node of [trend.crosshair, trend.focus, trend.lagFocus]) show(node, false);
    return;
  }
  trend.crosshair.setAttribute("x1", p.px);
  trend.crosshair.setAttribute("x2", p.px);
  trend.focus.setAttribute("cx", p.px);
  trend.focus.setAttribute("cy", p.py);
  show(trend.crosshair, true);
  show(trend.focus, true);
  show(trend.lagFocus, p.ly !== null);
  if (p.ly !== null) {
    trend.lagFocus.setAttribute("cx", p.px);
    trend.lagFocus.setAttribute("cy", p.ly);
  }
  const row = p.row;
  const lines = [
    `Value     ${short(p.value)}${p.delta !== null && p.delta !== 0 ? `  (${signed(p.delta)})` : ""}`,
    row.timestamp != null ? `Event     ${clock(row.timestamp)}` : null,
    `Received  ${clock(row.received)}`,
    p.lag !== null ? `Lag       ${Math.round(p.lag)} ms` : null,
    `Source    ${row.source}${row.group ? ` g${row.group}v${row.variation}` : ""}`,
    row.flags.length ? `Flags     ${row.flags.join(" ")}` : null,
  ].filter(Boolean);
  const notes = [];
  if (p.missed) {
    notes.push(h("div", { class: "bad" }, trend.deadband === null
      ? "Changed with no event"
      : `Left ${short(p.ref)} ± ${short(trend.deadband)} with no event`));
  }
  if (row.frame !== null) notes.push(h("div", { class: "muted" }, `Click to show frame ${row.frame}`));
  tip.replaceChildren(lines.join("\n"), ...notes);
  tip.hidden = false;
  const flip = p.px + 16 + tip.offsetWidth > trend.width;
  tip.style.left = `${flip ? p.px - 16 - tip.offsetWidth : p.px + 16}px`;
  tip.style.top = "22px";
}

new ResizeObserver(() => {
  if (state.history && !$("trend").hidden) renderTrend();
}).observe($("trend-chart"));

// Picking never expands a collapsed panel, so stepping through points with the arrow keys
// leaves it hidden; on Commands the tab stays, so several points can be operated in turn.
function pickPoint(row) {
  openHistory(row.type, row.index);
  if (state.panelTab !== "commands") showPanelTab("point");
  if (row.frame !== null) selectEntry(row.frame, false);
}

// -- Controls ----------------------------------------------------------------

// The writer: one form for the output being written, moved under that output's row. It is
// moved rather than rebuilt so a table redraw keeps what is typed in it.
function writerKey() {
  return state.writer ? `${state.writer.type}:${state.writer.index}` : null;
}

function writerPending(key) {
  return [...state.pending.values()].some(({ op }) => op && op.key === key);
}

const FIRST_FIELDS = { analog_output: "control-value", octet_string: "control-text" };

function openWriter(type, index, host) {
  state.writer = { type, index, host };
  if (type === "analog_output") $("control-value").value = initialValue(state.points.get(writerKey()));
  $("control-text").value = "";
  renderAnalogAuto();
  $("writer-more").open = false;
  writerForm.hidden = false;
  renderWriter();
  placeWriter();
  if (!state.writer) return;
  const first = FIRST_FIELDS[type] ? $(FIRST_FIELDS[type]) : $("writer-quick").querySelector("button");
  (first ?? $("writer-close")).focus();
}

function closeWriter() {
  if (!state.writer) return;
  const { host } = state.writer;
  const k = writerKey();
  const hadFocus = writerForm.contains(document.activeElement);
  state.writer = null;
  writerForm.hidden = true;
  $("other-writer").append(writerForm);
  $("point-rows").querySelector("tr.writer-row")?.remove();
  if (hadFocus && host === "row") $("point-rows").querySelector(`tr[data-key="${CSS.escape(k)}"] button.write`)?.focus();
}

// Under its row, or in the Write to index menu for a point picked by index there. A row no
// longer shown (another tab, filtered out) closes the writer.
function placeWriter() {
  const box = $("point-rows").querySelector("tr.writer-row");
  if (state.writer?.host !== "row") {
    box?.remove();
    if (state.writer?.host === "menu" && writerForm.parentElement !== $("other-writer")) {
      $("other-writer").append(writerForm);
    }
    alignWriter();
    return;
  }
  const row = $("point-rows").querySelector(`tr[data-key="${CSS.escape(writerKey())}"]`);
  if (!row) {
    closeWriter();
    return;
  }
  const host = box ?? h("tr", { class: "writer-row" }, h("td", {}));
  const cell = host.firstElementChild;
  cell.colSpan = $("points-table").tHead.rows[0].cells.length;
  if (writerForm.parentElement !== cell) cell.append(writerForm);
  if (row.nextElementSibling !== host) row.after(host);
  alignWriter();
}

// Under the row's Write button, moved left only as far as the box needs to fit the table, with
// its notch still pointing at the button.
function alignWriter() {
  const box = $("point-rows").querySelector("tr.writer-row");
  const button = state.writer?.host === "row" ? box?.previousElementSibling?.querySelector("td.ops")?.querySelector("button")
    : null;
  if (!button) {
    writerForm.style.marginLeft = "";
    return;
  }
  const cell = box.firstElementChild;
  const style = getComputedStyle(cell);
  const start = cell.getBoundingClientRect().left + parseFloat(style.paddingLeft);
  const width = cell.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  const at = button.getBoundingClientRect();
  const margin = Math.max(0, Math.min(at.left - start, width - writerForm.offsetWidth));
  writerForm.style.marginLeft = `${margin}px`;
  writerForm.style.setProperty("--caret", `${at.left - start - margin + at.width / 2 - 6}px`);
}

new ResizeObserver(() => alignWriter()).observe($("points-table"));

// The value or operation a control set, as a few words.
function controlWhat(request) {
  if (request.kind === "crob") return OPERATION_LABELS[request.code] ?? request.code;
  return request.kind === "analog" ? `= ${request.value}` : `"${request.text}"`;
}

function frameRange(frames) {
  if (!frames) return "";
  return frames[0] === frames[1] ? frameLink(frames[0]) : [frameLink(frames[0]), "–", frameLink(frames[1])];
}

function renderWriter() {
  if (!state.writer) return;
  const { type, index } = state.writer;
  const k = writerKey();
  const kind = CONTROL_KINDS[type];
  const point = state.profile.get(k);
  $("writer-title").replaceChildren(`${KIND_LABELS[kind]} ${index}`,
    point ? h("span", { title: point.description || null }, ` ${point.name}`)
      : state.profileLoaded ? h("span", { class: "extra" }, " not in profile") : "");
  // Disabled, not just hidden: browsers still validate hidden fields, so an invalid
  // value left in another kind's field would block the send without showing why.
  const groups = [
    ["crob-fields", "crob"], ["analog-main", "analog"], ["analog-fields", "analog"], ["octet-fields", "octet_string"],
  ];
  for (const [id, groupKind] of groups) {
    const group = $(id);
    group.hidden = kind !== groupKind;
    for (const field of group.querySelectorAll("input, select")) field.disabled = kind !== groupKind;
  }
  const offline = state.status.state !== "online";
  const quick = $("writer-quick");
  const focused = quick.contains(document.activeElement) ? document.activeElement.textContent : null;
  quick.hidden = kind !== "crob";
  quick.replaceChildren(...(kind === "crob" ? quickOperations(point, recentOperations(index)) : []).map((code) => {
    const busy = opPending(k, code);
    return h("button", {
      type: "button", class: busy ? "busy" : null, "aria-busy": busy ? "true" : null,
      disabled: offline || busy, onclick: () => quickSend(index, code),
    }, OPERATION_LABELS[code]);
  }));
  if (focused !== null) [...quick.querySelectorAll("button")].find((button) => button.textContent === focused)?.focus();
  $("writer-more").hidden = kind === "octet_string";
  // A binary output's quick buttons send; Send sends the operation picked under More options.
  const sendButton = $("control-send");
  sendButton.hidden = kind === "crob" && !$("writer-more").open;
  sendButton.textContent = kind === "octet_string" ? "Write" : "Send";
  const pending = writerPending(k);
  sendButton.classList.toggle("busy", pending);
  sendButton.toggleAttribute("aria-busy", pending);
  sendButton.disabled = offline || pending;
  // An octet string is written, not selected or operated; a profile allowing one mode fixes it.
  $("control-mode").hidden = kind === "octet_string" || (point?.control_modes ?? []).length === 1;
  const result = state.lastControls[k];
  const outcome = $("writer-outcome");
  if (pending) {
    outcome.replaceChildren("Running…");
  } else if (result) {
    const failed = controlFailed(result);
    outcome.replaceChildren(
      h("span", { class: failed ? "failed" : "ok" }, `${failed ? "✗" : "✓"} ${controlWhat(result.request)} · ${outcomeText(result)}`),
      ` at ${clock(result.time, false)}`, h("span", {}, result.frames ? [", frames ", frameRange(result.frames)] : ""));
  } else {
    outcome.replaceChildren();
  }
  alignWriter();
}

$("writer-more").addEventListener("toggle", renderWriter);

// The variation picked under More options, or the one the typed value calls for.
function analogVariation() {
  const picked = $("control-variation").value;
  return picked === "auto" ? autoVariation($("control-value").value) : Number(picked);
}

function renderAnalogAuto() {
  const text = $("control-value").value;
  const auto = $("control-variation").value === "auto" && text !== "";
  $("analog-auto").textContent = auto ? `as ${VARIATION_LABELS[autoVariation(text)]}` : "";
}

$("control-value").addEventListener("input", renderAnalogAuto);
$("control-variation").addEventListener("change", renderAnalogAuto);

// Any index, reported or not, as the table only lists outputs the outstation or the profile names.
$("other-point").addEventListener("submit", (event) => {
  event.preventDefault();
  openWriter($("other-type").value, Number($("other-index").value), "menu");
});
$("writer-close").addEventListener("click", closeWriter);

// A click anywhere but the writer or a Write button closes a writer opened from a row. The path is
// taken as dispatched, since a quick button clicked inside the writer is replaced before the click
// reaches the document.
function insideWriter(event) {
  return event.composedPath().some((el) => el.id === "writer" || el.classList?.contains("ops"));
}

// Selecting text in a field and releasing outside the box clicks outside it, so a press that
// started inside keeps the box open.
let pressedInside = false;
document.addEventListener("pointerdown", (event) => { pressedInside = insideWriter(event); });
document.addEventListener("click", (event) => {
  if (state.writer?.host !== "row" || pressedInside || insideWriter(event)) return;
  closeWriter();
});

// Operations last sent to a binary output, most recent first. Kept in this browser per outstation
// and point, so a point's quick buttons offer what was last used on it.
function recentKey(index) {
  return `recent-ops:${outstationLabel(state.settings.connection)}:${index}`;
}

function recentOperations(index) {
  if (!state.settings) return [];
  try {
    const stored = JSON.parse(localStorage.getItem(recentKey(index)) ?? "[]");
    return Array.isArray(stored) ? stored.filter((code) => Object.hasOwn(OPERATION_LABELS, code)) : [];
  } catch {
    return [];
  }
}

function noteOperation(index, code) {
  if (!state.settings) return;
  localStorage.setItem(recentKey(index), JSON.stringify(rememberOperation(recentOperations(index), code)));
  if (writerKey() === `binary_output:${index}`) renderWriter();
}

// A quick button takes its operation from the button and the pulse timing from More options.
function quickSend(index, code) {
  const key = `binary_output:${index}`;
  const sent = request({
    type: "command",
    kind: "crob",
    index,
    mode: quickMode(state.profile.get(key), $("control-sbo").checked),
    code,
    on_time: Number($("control-on-time").value),
    off_time: Number($("control-off-time").value),
    count: Number($("control-count").value),
  }, `BO ${index} ${OPERATION_LABELS[code]}`, { op: { key, code } });
  if (sent) noteOperation(index, code);
}

writerForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!state.writer) return;
  const { type, index } = state.writer;
  const key = writerKey();
  const kind = CONTROL_KINDS[type];
  const message = { type: "command", kind, index, mode: quickMode(state.profile.get(key), $("control-sbo").checked) };
  if (kind === "crob") {
    Object.assign(message, {
      code: $("control-code").value,
      on_time: Number($("control-on-time").value),
      off_time: Number($("control-off-time").value),
      count: Number($("control-count").value),
    });
  } else if (kind === "octet_string") {
    message.text = $("control-text").value;
  } else {
    Object.assign(message, { value: Number($("control-value").value), variation: analogVariation() });
  }
  const code = { crob: message.code, analog: "set", octet_string: "write" }[kind];
  const what = kind === "crob" ? OPERATION_LABELS[code] : code;
  const sent = request(message, `${KIND_LABELS[kind]} ${index} ${what}`, { op: { key, code, form: true } });
  if (sent && kind === "crob") noteOperation(index, message.code);
});

// -- Control log -------------------------------------------------------------

function commandText(request) {
  if (request.kind === "crob") {
    const label = OPERATION_LABELS[request.code] ?? request.code;
    return `${label}, on ${request.on_time} ms, off ${request.off_time} ms, count ${request.count}`;
  }
  if (request.kind === "analog") {
    return `${request.value} as ${VARIATION_LABELS[request.variation] ?? `variation ${request.variation}`}`;
  }
  return `"${request.text}"`;
}

function modeText(request) {
  if (request.kind === "octet_string") return "write";
  return request.mode === "direct" ? "direct" : "select/operate";
}

function frameLink(number) {
  return h("button", { type: "button", class: "frame-link", title: `Show frame ${number}`, onclick: () => showFrame(number) },
    number);
}

// A control sent to another outstation names it, since this page's profile does not describe it.
function controlRow(result, here) {
  const { request } = result;
  const own = result.outstation === here;
  const point = own ? state.profile.get(controlKey(request)) : undefined;
  const name = point ? ` ${point.name}` : "";
  const where = own || !result.outstation ? "" : ` @ ${result.outstation}`;
  return h("tr", { class: controlFailed(result) ? "failed" : "" },
    h("td", {}, clock(result.time, false)),
    h("td", {}, `${KIND_LABELS[request.kind]} ${request.index}${name}${where}`),
    h("td", {}, commandText(request)),
    h("td", {}, modeText(request)),
    h("td", { class: "outcome" }, result.error ?? result.points.map((p) => `${p.index}: ${pointStatus(p)}`).join(", ")),
    h("td", {}, frameRange(result.frames)),
  );
}

// A control among the open point's reports: when it was sent, what and how, and its outcome.
function commandRow(result) {
  const { request } = result;
  const failed = controlFailed(result);
  return h("tr", { class: `command${failed ? " failed" : ""}` },
    h("td", {}, clock(result.time)),
    h("td", { colspan: 5 }, `Sent ${commandText(request)}, ${modeText(request)}: `,
      h("span", { class: "outcome" }, outcomeText(result) || "no status")),
    h("td", { class: "r" }, frameRange(result.frames)),
  );
}

// The newest control sent to this point at the configured outstation: ✓ or ✗, details on hover.
function lastMark(k) {
  const result = state.lastControls[k];
  if (!result) return "";
  const { request } = result;
  const failed = controlFailed(result);
  return h("span", {
    class: `mark${failed ? " failed" : ""}`,
    title: `${clock(result.time, false)} ${commandText(request)} (${modeText(request)}): ${outcomeText(result)}`,
  }, failed ? "✗" : "✓");
}

function renderControls() {
  const here = state.settings ? outstationLabel(state.settings.connection) : null;
  state.lastControls = lastControls(state.controls, here);
  $("control-rows").replaceChildren(...state.controls.slice().reverse().map((result) => controlRow(result, here)));
  $("control-empty").hidden = state.controls.length > 0;
  $("control-clear").disabled = state.controls.length === 0;
  renderHistory();
  for (const cell of $("point-rows").querySelectorAll("td.ops")) {
    cell.querySelector(".mark")?.remove();
    cell.append(lastMark(cell.parentElement.dataset.key));
  }
  renderWriter();
}

$("control-clear").addEventListener("click", () => send({ type: "control_log_clear" }));

// -- Frame log ---------------------------------------------------------------

function visible(entry) {
  if (state.dir !== "all" && entry.direction !== state.dir) return false;
  return !state.filter || entry.summary.toLowerCase().includes(state.filter);
}

function logRow(entry, gap) {
  const cls = [
    entry.kind === "event" ? "event" : (entry.direction || "").toLowerCase(),
    entry.error ? "err" : "",
    entry.kind === "frame" ? "pick" : "",
    entry.number === state.selected ? "selected" : "",
  ].join(" ");
  return h("tr", { class: cls, "data-number": entry.number,
    onclick: entry.kind === "frame" ? () => selectEntry(entry.number, false) : undefined },
    h("td", { class: "r" }, entry.number),
    h("td", {}, clock(entry.time)),
    h("td", { class: "r gap" }, gapText(gap)),
    h("td", {}, entry.direction || ""),
    h("td", { class: "r" }, entry.kind === "frame" ? entry.length : ""),
    h("td", { title: entry.summary }, entry.summary),
  );
}

function atBottom() {
  const box = $("log-scroll");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 30;
}

function trim() {
  if (state.log.length > MAX_LOG_ROWS) {
    state.log.splice(0, state.log.length - MAX_LOG_ROWS);
    state.noOlder = false;
    return true;
  }
  return false;
}

// Rows for entries in log order, each timed from the frame before it in the whole log.
function logRows(entries, before) {
  const gaps = frameGaps(entries, before);
  return entries.map((entry, i) => [entry, gaps[i]]).filter(([entry]) => visible(entry))
    .map(([entry, gap]) => logRow(entry, gap));
}

function lastFrame() {
  return state.log.findLast((entry) => entry.kind === "frame") ?? null;
}

function appendLog(entries, full) {
  const follow = atBottom();
  const before = lastFrame();
  state.log.push(...entries);
  const trimmed = trim();
  if (full || trimmed) renderLog();
  else if (!state.paused) $("log-list").append(...logRows(entries, before));
  if (!state.paused && (follow || full)) $("log-scroll").scrollTop = $("log-scroll").scrollHeight;
}

function prependLog(entries) {
  state.loadingOlder = false;
  if (!entries.length) {
    state.noOlder = true;
    return;
  }
  const box = $("log-scroll");
  const before = box.scrollHeight;
  state.log.unshift(...entries);
  // The row that was first now has a frame before it, so its gap changes too.
  renderLog();
  box.scrollTop += box.scrollHeight - before;
}

function renderLog() {
  $("log-list").replaceChildren(...logRows(state.log, null));
}

$("log-scroll").addEventListener("scroll", () => {
  const box = $("log-scroll");
  if (box.scrollTop < 40 && !state.loadingOlder && !state.noOlder && state.log.length) {
    state.loadingOlder = true;
    send({ type: "log_page", before: state.log[0].number, limit: PAGE });
  }
});

for (const radio of document.querySelectorAll('input[name="dir"]')) {
  radio.addEventListener("change", () => { state.dir = radio.value; renderLog(); });
}

$("log-filter").addEventListener("input", () => {
  state.filter = $("log-filter").value.trim().toLowerCase();
  renderLog();
});

$("log-pause").addEventListener("click", () => {
  state.paused = !state.paused;
  $("log-pause").textContent = state.paused ? "Resume" : "Pause";
  $("log-pause").setAttribute("aria-pressed", String(state.paused));
  if (!state.paused) {
    renderLog();
    $("log-scroll").scrollTop = $("log-scroll").scrollHeight;
  }
});

$("log-clear").addEventListener("click", () => send({ type: "log_clear" }));

// -- Panel -------------------------------------------------------------------

// Each panel tab with its tab button, tools and body.
const PANEL_TABS = {
  point: ["tab-point", "point-tools", "history-body"],
  frames: ["tab-frames", "frames-tools", "log-panes"],
  commands: ["tab-commands", "commands-tools", "commands-body"],
};

// Frame rows keep arriving while the log is hidden, so showing it again lands on the newest.
function followNewest() {
  if (!state.paused) $("log-scroll").scrollTop = $("log-scroll").scrollHeight;
}

// A remembered tab this page does not have shows Frames. The point's tools wait for a point.
function showPanelTab(name) {
  const tab = Object.hasOwn(PANEL_TABS, name) ? name : "frames";
  const returning = tab === "frames" && state.panelTab !== "frames";
  state.panelTab = tab;
  localStorage.setItem("panel-tab", tab);
  for (const [other, [tabId, toolsId, bodyId]] of Object.entries(PANEL_TABS)) {
    $(tabId).setAttribute("aria-selected", String(other === tab));
    $(toolsId).hidden = other !== tab || (other === "point" && !state.history);
    $(bodyId).hidden = other !== tab;
  }
  if (returning) followNewest();
}

function setPanelCollapsed(collapsed) {
  $("workspace").classList.toggle("panel-collapsed", collapsed);
  $("panel-toggle").setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem("panel-collapsed", collapsed ? "1" : "");
  if (!collapsed && state.panelTab === "frames") followNewest();
}

// A frame number elsewhere on the page shows that frame in the log.
function showFrame(number) {
  setPanelCollapsed(false);
  showPanelTab("frames");
  selectEntry(number, true);
}

for (const [name, [tabId]] of Object.entries(PANEL_TABS)) {
  $(tabId).addEventListener("click", () => {
    setPanelCollapsed(false);
    showPanelTab(name);
  });
}

$("panel-toggle").addEventListener("click", () => {
  setPanelCollapsed(!$("workspace").classList.contains("panel-collapsed"));
});
showPanelTab(state.panelTab);
setPanelCollapsed(localStorage.getItem("panel-collapsed") === "1");

function selectEntry(number, scroll) {
  state.selected = number;
  for (const row of $("log-list").querySelectorAll("tr.selected")) row.classList.remove("selected");
  const row = $("log-list").querySelector(`tr[data-number="${number}"]`);
  if (row) {
    row.classList.add("selected");
    if (scroll) row.scrollIntoView({ block: "center" });
  }
  send({ type: "frame", number });
}

// A tree line that knows its frame octets carries them as "start-end" runs.
const spansAttr = (node) => (node.spans && node.spans.length ? node.spans.map(([a, b]) => `${a}-${b}`).join(",") : null);

function treeNode(node, depth) {
  const spans = spansAttr(node);
  if (!node.children.length) return h("li", { class: "leaf", "data-spans": spans, tabindex: spans ? "0" : null }, node.label);
  return h("li", {}, h("details", { open: depth < 3 }, h("summary", { "data-spans": spans }, node.label),
    h("ul", {}, node.children.map((child) => treeNode(child, depth + 1)))));
}

function renderDetail(frame) {
  $("decode").replaceChildren(h("ul", {}, frame.tree.map((node) => treeNode(node, 0))));
  const entry = state.log.find((e) => e.number === frame.number);
  const bytes = frame.hex ? frame.hex.split(" ") : [];
  const lines = [];
  for (let offset = 0; offset < bytes.length; offset += 16) {
    const row = bytes.slice(offset, offset + 16).flatMap((byte, i) =>
      [i ? " " : "", h("span", { class: "byte", "data-i": offset + i }, byte)]);
    lines.push(h("span", { class: "offset" }, offset.toString(16).padStart(4, "0")), "  ", ...row, "\n");
  }
  $("hex").className = `scroll hex ${entry && entry.direction ? entry.direction.toLowerCase() : ""}`;
  $("hex").replaceChildren(...lines);
}

// -- Decode and hex, linked --------------------------------------------------

const runs = (label) => label.dataset.spans.split(",").map((run) => run.split("-").map(Number));

function highlight(label) {
  for (const node of document.querySelectorAll("#decode .hl, #hex .hl")) node.classList.remove("hl");
  if (!label) return;
  label.classList.add("hl");
  const bytes = $("hex").querySelectorAll(".byte");
  for (const [start, end] of runs(label)) {
    for (let i = start; i < end && i < bytes.length; i += 1) bytes[i].classList.add("hl");
  }
}

// Pointing at a tree line marks its octets in the hex.
const pointLine = (event) => highlight(event.target.closest("#decode [data-spans]"));
$("decode").addEventListener("mouseover", pointLine);
$("decode").addEventListener("focusin", pointLine);
$("decode").addEventListener("mouseleave", () => highlight(null));

// Pointing at an octet marks the innermost tree line that covers it; children follow their
// parent in document order, so the last match is the innermost.
$("hex").addEventListener("mouseover", (event) => {
  const byte = event.target.closest(".byte");
  if (!byte) return;
  const i = Number(byte.dataset.i);
  const lines = [...$("decode").querySelectorAll("[data-spans]")];
  highlight(lines.findLast((line) => runs(line).some(([start, end]) => i >= start && i < end)) ?? null);
});
$("hex").addEventListener("mouseleave", () => highlight(null));

function clearDetail() {
  $("decode").replaceChildren(h("p", { class: "empty" }, "Select a frame to see its layers."));
  $("hex").replaceChildren();
}

// -- Layout ------------------------------------------------------------------

$("banner-close").addEventListener("click", () => { $("banner").hidden = true; });

// Dragging a divider or pressing arrow keys on it resizes the section below it. The points
// fill what is left, so a section grows only while the points keep their minimum height.
const UPPER_MIN = 120;

function resizer(divider, target, min) {
  let start = 0;
  let max = Infinity;
  const begin = () => {
    start = target.getBoundingClientRect().height;
    max = start + Math.max(0, $("upper").getBoundingClientRect().height - UPPER_MIN);
  };
  // Moving the divider down shrinks the section below it.
  const resize = (offset) => { target.style.height = `${Math.max(min, Math.min(max, start - offset))}px`; };
  divider.addEventListener("pointerdown", (event) => {
    begin();
    const startY = event.clientY;
    const move = (e) => resize(e.clientY - startY);
    const up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); };
    addEventListener("pointermove", move);
    addEventListener("pointerup", up);
    event.preventDefault();
  });
  divider.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    begin();
    resize(event.key === "ArrowDown" ? 24 : -24);
    event.preventDefault();
  });
}

resizer($("divider"), $("panel"), 120);

// The stored filter is checked against the profile once the snapshot brings it.
$("point-filter").value = state.pointFilter;
renderTabs();
renderControls();
openSocket();
