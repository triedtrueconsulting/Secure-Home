// The charts on the Watch page. Bars and squares are plain page elements, which is the
// lightest thing for the netbook to draw. Pointing at one shows its numbers in words.

import { ago, capital, clockTime, make, readable } from "./watch.js";

const HOUR = 3600;
const SOURCES = { camera: "Cameras", wifi: "Wi-Fi", bluetooth: "Bluetooth" };
const DISTANCES = ["near", "medium", "far"];
const MAX_MARKS = 10;
// Fewer sightings than this in a week say nothing about a habit.
const PATTERN_MINIMUM = 5;
const LOW_BATTERY = 25;
const FULL_DISK = 90;
const FAILED_CHECKS = 3;

export const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
export const hourName = (hour) =>
  new Date(2000, 0, 1, hour).toLocaleTimeString([], { hour: "numeric" });
export const between = (hour) => `${hourName(hour)} to ${hourName((hour + 1) % 24)}`;

function isNight(hour, night) {
  const from = Number(night.from.slice(0, 2));
  const to = Number(night.to.slice(0, 2));
  return from > to ? hour >= from || hour < to : hour >= from && hour < to;
}

/** A panel whose line of text changes to the numbers under the pointer. */
export function panel(title, summary, ...children) {
  const line = make("p", { className: "readout", textContent: summary });
  const box = make("section", { className: "panel" },
    make("div", { className: "title" }, make("h2", { textContent: title }), line), ...children.filter(Boolean));
  box.addEventListener("pointerover", (event) => {
    line.textContent = event.target.closest("[data-say]")?.dataset.say ?? summary;
  });
  box.addEventListener("pointerleave", () => { line.textContent = summary; });
  return box;
}

export function say(node, text) {
  node.dataset.say = text;
  return node;
}

/** One lane for each sensor on a shared clock, so that things noticed together line up. */
export function dayChart({ history, night }, now, alertStart) {
  const end = new Date(now * 1000);
  end.setMinutes(0, 0, 0);
  const first = end.getTime() / 1000 - 23 * HOUR;
  const hours = Array.from({ length: 24 }, (_, index) => new Date((first + index * HOUR) * 1000).getHours());
  const lanes = Object.entries(SOURCES).filter(([kind]) => history[kind]).map(([kind, name]) => {
    const counts = new Array(24).fill(0);
    for (const time of history[kind]) {
      const index = Math.floor((time - first) / HOUR);
      if (index >= 0 && index < 24) counts[index] += 1;
    }
    return { name, counts, total: counts.reduce((sum, count) => sum + count, 0) };
  });
  const alertHour = alertStart ? Math.floor((alertStart - first) / HOUR) : -1;
  const highest = Math.max(1, ...lanes.flatMap(({ counts }) => counts));
  const together = hours.map((_, index) => lanes.reduce((sum, { counts }) => sum + counts[index], 0));
  const total = together.reduce((sum, count) => sum + count, 0);
  const busiest = together.indexOf(Math.max(...together));
  const summary = total
    ? `${plural(total, "unknown sighting")}. Busiest from ${between(hours[busiest])}.`
    : "Nothing unknown was noticed.";
  const rows = lanes.flatMap(({ name, counts, total: laneTotal }) => [
    make("span", { className: "lane-name" }, make("b", { textContent: laneTotal }), name),
    make("div", { className: "lane", role: "img", ariaLabel: `${name}: ${plural(laneTotal, "unknown sighting")} in 24 hours` },
      ...counts.map((count, index) => {
        const bar = make("i", { className: index === alertHour ? "alerting" : "" });
        bar.style.height = `${(100 * count) / highest}%`;
        const slot = make("span", { className: isNight(hours[index], night) ? "night" : "" }, count ? bar : null);
        return say(slot, `${name}, ${between(hours[index])}: ${count || "none"}`);
      })),
  ]);
  const axis = make("div", { className: "axis" },
    ...hours.map((hour) => make("span", { textContent: hour % 6 === 0 ? hourName(hour) : "" })));
  return panel("Last 24 hours", summary,
    make("div", { className: "lanes" }, ...rows, make("span"), axis),
    make("p", { className: "key" }, make("i", { className: "night" }), `Night. The tallest bar is ${highest}.`));
}

/** Seven nights, each drawn from noon to noon so that a night is not cut in two. */
export function weekChart({ history }, now) {
  const noon = new Date(now * 1000);
  if (noon.getHours() < 12) noon.setDate(noon.getDate() - 1);
  noon.setHours(12, 0, 0, 0);
  const days = Array.from({ length: 7 }, (_, index) => {
    const day = new Date(noon);
    day.setDate(day.getDate() - index);
    return day;
  });
  const cells = days.map(() => new Array(24).fill(0));
  for (const time of Object.values(history).flatMap((times) => times ?? [])) {
    const row = days.findIndex((day) => time * 1000 >= day.getTime());
    if (row >= 0) cells[row][(new Date(time * 1000).getHours() + 12) % 24] += 1;
  }
  const byHour = Array.from({ length: 24 }, (_, column) => cells.reduce((sum, row) => sum + row[column], 0));
  const total = byHour.reduce((sum, count) => sum + count, 0);
  const highest = Math.max(1, ...cells.flat());
  const busiest = byHour.indexOf(Math.max(...byHour));
  const nights = cells.filter((row) => row[busiest] > 0).length;
  const summary = total >= PATTERN_MINIMUM
    ? `Most often from ${between((busiest + 12) % 24)}, on ${nights} of 7 nights.`
    : "Not enough has been logged yet to show a habit.";
  const step = (count) => (count ? Math.ceil((4 * count) / highest) : 0);
  const rows = days.flatMap((day, row) => {
    const name = day.toLocaleDateString([], { weekday: "short" });
    return [
      make("span", { className: "lane-name", textContent: name }),
      make("div", { className: "squares" }, ...cells[row].map((count, column) => {
        const hour = (column + 12) % 24;
        const date = new Date(day.getTime() + (column < 12 ? 0 : 24 * HOUR * 1000));
        const when = date.toLocaleDateString([], { weekday: "long" });
        return say(make("i", { className: `step-${step(count)}` }), `${when}, ${between(hour)}: ${count || "none"}`);
      })),
    ];
  });
  const axis = make("div", { className: "axis" }, ...Array.from({ length: 24 }, (_, column) =>
    make("span", { textContent: column % 6 === 0 ? hourName((column + 12) % 24) : "" })));
  const chart = make("div", { className: "lanes week", role: "img", ariaLabel: `Unknown sightings by night and hour. ${summary}` },
    ...rows, make("span"), axis);
  return panel("Past 7 nights", summary, chart, make("p", { className: "key" },
    "Fewer", ...[1, 2, 3, 4].map((shade) => make("i", { className: `step-${shade}` })),
    `More, up to ${highest} an hour`));
}

/** How far each device is. One receiver can't tell direction, so none is drawn. */
export function nearbyChart({ nearby, bluetooth }) {
  const unknown = nearby.filter(({ known }) => !known).length;
  const summary = nearby.length
    ? `${unknown || "No"} unknown, ${nearby.length - unknown} recognized.`
    : "No devices in range.";
  const kinds = ["wifi", ...(bluetooth ? ["bluetooth"] : [])];
  const cells = DISTANCES.flatMap((distance) => [
    make("span", { className: "lane-name", textContent: capital(distance) }),
    ...kinds.map((kind) => {
      const here = nearby.filter((one) => one.kind === kind && one.distance === distance).sort((a, b) => a.known - b.known);
      const strangers = here.filter(({ known }) => !known).length;
      const marks = here.slice(0, MAX_MARKS).map(({ known }) => make("i", { className: known ? "known" : "unknown" }));
      const more = here.length > MAX_MARKS ? `+${here.length - MAX_MARKS}` : null;
      return say(make("div", { className: "marks" }, ...marks, more),
        `${SOURCES[kind]}, ${distance}: ${strangers} unknown, ${here.length - strangers} recognized`);
    }),
  ]);
  const grid = make("div", { className: "range", role: "img", ariaLabel: `Devices in range. ${summary}` },
    make("span"), ...kinds.map((kind) => make("b", { textContent: SOURCES[kind] })), ...cells);
  grid.style.gridTemplateColumns = `max-content repeat(${kinds.length}, 1fr)`;
  return panel("In range now", summary, grid, make("p", { className: "key" },
    make("i", { className: "unknown" }), "Unknown", make("i", { className: "known" }), "Recognized"),
  make("p", { className: "key", textContent: "Distance is rough. Direction can't be measured." }));
}

const WIFI = { listening: [true, "Listening"], off: [null, "Turned off"], starting: [null, "Starting"] };
const BLUETOOTH = { watching: [true, "Listening"], stopped: [false, "Not running"] };

/** Whether a camera is working. good is null when that is not known. */
function checkCamera(camera, status, overview) {
  const { battery = null, failures = 0, online = null } = overview.cameras[camera.name] ?? {};
  const warnings = [...(overview.cameras[camera.name]?.warnings ?? []), ...(overview.health?.[camera.name] ?? [])];
  const low = battery !== null && battery <= LOW_BATTERY;
  const seen = camera.current ? "Sending" : camera.time ? `Picture ${ago(camera.time, status.time)}` : "No picture yet";
  const gone = online === false || failures >= FAILED_CHECKS;
  const text = warnings[0] ?? (online === false ? "Offline" : gone ? "Not answering" : low ? "Charge it soon" : seen);
  const good = warnings.length || low || gone ? false : camera.current || camera.time ? true : null;
  return { name: capital(readable(camera.name)), good, text, level: battery, unit: "battery" };
}

/** Whether every camera and sensor is working. good is null when it is neither. */
export function checks(status, overview, cameras) {
  const rows = cameras.map((camera) => checkCamera(camera, status, overview));
  if (status.mode !== "lite") {
    rows.push({ name: "Frigate", good: status.frigate === "running" ? true : null, text: capital(status.frigate) });
  }
  if (!status.windows && !status.nas) {
    const [wifiGood, wifiText] = WIFI[overview.wifi] ?? [false, capital(overview.wifi.replace(/_/g, " "))];
    rows.push({ name: "Wi-Fi watch", good: wifiGood, text: wifiText });
  }
  if (overview.bluetooth && !status.windows && !status.nas) {
    const { state, problem, learned } = overview.bluetooth;
    const [good, text] = problem ? [false, "Has a problem, see Nearby"]
      : state === "learning" ? [null, `Learning, ${Math.floor(learned * 100)}% done`]
        : BLUETOOTH[state] ?? [null, capital(state)];
    rows.push({ name: "Bluetooth", good, text });
  }
  const { copies } = overview;
  if (copies?.host) {
    const { problem, waiting } = copies;
    const text = problem ? "Not copying, see System" : waiting ? `${plural(waiting, "clip")} waiting` : "All clips copied";
    rows.push({ name: "TrueNAS copies", good: !problem, text });
  }
  const used = status.disk_used_percent;
  rows.push(status.disk_missing
    ? { name: "Storage", good: false, text: "The drive is missing" }
    // The Windows app makes room by deleting the oldest recordings.
    : { name: "Storage", good: status.windows || used < FULL_DISK, text: `${status.disk_free_gb} GB free`, level: used, unit: "used" });
  // Storage has its own line above.
  const problem = overview.health?.[""]?.find((text) => !text.startsWith("Storage"));
  if (problem) rows.push({ name: "Health", good: false, text: problem });
  if (status.battery) {
    const { percent, charging } = status.battery;
    rows.push({ name: "This computer", good: charging, text: charging ? "Plugged in" : "On battery", level: percent, unit: "battery" });
  }
  return rows;
}

const MARKS = { true: ["good", "Working", "M3 8.5 6.5 12 13 4"], false: ["bad", "Needs attention", "M8 3V9M8 11.5V13.5"], null: ["idle", "Waiting, off or worth knowing", "M4 8H12"] };

function mark(good) {
  const [name, words, shape] = MARKS[good];
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", `mark ${name}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", words);
  path.setAttribute("d", shape);
  svg.append(path);
  return svg;
}

export function checkList(rows) {
  return make("ul", { className: "checks" }, ...rows.map(({ name, good, text, level = null, unit }) => {
    const meter = make("span", { className: "meter" });
    if (level !== null) {
      const fill = make("i");
      fill.style.width = `${level}%`;
      meter.append(make("span", {}, fill), `${level}% ${unit}`);
    }
    return make("li", {}, mark(good), make("b", { textContent: name }), make("span", { textContent: text }), meter);
  }));
}

export const cameraCheck = (camera, status, overview) => {
  const { good, text, level, unit } = checkCamera(camera, status, overview);
  return checkList([{ name: MARKS[good][1], good, text, level, unit }]);
};

export function systemsCheck(status, overview, cameras) {
  const rows = checks(status, overview, cameras);
  const bad = rows.filter(({ good }) => good === false).length;
  const summary = bad ? `${plural(bad, "thing needs", "things need")} attention.` : "Nothing needs attention.";
  return panel("Systems check", summary, checkList(rows));
}
