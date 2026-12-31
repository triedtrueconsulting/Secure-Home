// The Watch page around the cameras: the open alert, what the sensors noticed, and the log.

import { cameraCheck, dayChart, nearbyChart, systemsCheck, weekChart } from "./charts.js";

// How far from an alert a camera's clip can be and still be shown with it.
const BEFORE_ALERT_SECONDS = 5 * 60;
const AFTER_ALERT_SECONDS = 15 * 60;

// Signals this close in time belong to the same incident.
const JOINED_SECONDS = 10 * 60;

const DISTANCES = { near: [3, "Near"], medium: [2, "Medium"], far: [1, "Far"] };

export function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

export const clockTime = (seconds) =>
  new Date(seconds * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
export const readable = (name) => (name === "suv" ? "SUV" : name.replace(/_/g, " "));

/** Bars that fill up as a device gets closer. Always beside the word. */
export function distanceMark(distance, more = "") {
  if (!DISTANCES[distance]) return make("span", { textContent: `Distance not known${more}` });
  return bars(...DISTANCES[distance], more);
}

/** The same for how well a Wi-Fi network is received, from its dBm. */
export const signalMark = (signal) =>
  bars(...(signal >= -60 ? [3, "Strong"] : signal >= -72 ? [2, "Medium"] : [1, "Weak"]));

function bars(lit, word, more = "") {
  const lines = [1, 2, 3].map((bar) => make("i", { className: bar <= lit ? "lit" : "" }));
  return make("span", { className: "distance" }, make("span", { className: "strength", ariaHidden: "true" }, ...lines), `${word}${more}`);
}

export const plate = (text) => make("span", { className: "plate", textContent: text });

const devices = (count) => (count === 1 ? "Unknown device" : `${count} unknown signals`);

const LEVEL_WORDS = { high: "High", check: "Check", low: "Low" };
export const scoreLine = ({ level, score }) => `${LEVEL_WORDS[level]}, ${score} of 100`;
export const whyLine = ({ reasons }) =>
  reasons.length ? `Why: ${reasons.map((reason) => `${reason.text} (${reason.points > 0 ? "+" : ""}${reason.points})`).join(", ")}.` : "";

/** The newest open alert, or null. */
export function newestAlert(alerts) {
  // An incident already contains what the sensors noticed until it ended.
  const { incident, ...rest } = alerts;
  // Losing power is never part of one, so it must not be hidden by it.
  if (incident && !alerts.power && Object.values(rest).every((alert) => alert.start <= incident.end + JOINED_SECONDS)) {
    return { kind: "incident", ...incident };
  }
  const open = Object.entries(alerts).map(([kind, alert]) => ({ ...alert, kind }));
  return open.sort((a, b) => b.start - a.start)[0] ?? null;
}

export function alertTitle(alert) {
  if (alert.kind === "incident") return alert.place ? `${alert.title} at ${alert.place}` : alert.title;
  const place = alert.place ? readable(alert.place) : "this computer";
  if (["protection", "power"].includes(alert.kind)) return alert.title;
  if (alert.kind !== "camera") return `Unknown device near ${place}`;
  const names = alert.names.map((name) => (Array.isArray(name) ? name[0] : name));
  const seen = names.length ? names.join(" and ") : `unknown ${alert.objects.map(readable).join(" and ") || "movement"}`;
  return capital(`${seen} at ${place}`);
}

/** The camera activity that belongs with an alert, if there is any. */
export function pictureFor(alert, activity) {
  const seen = activity.filter((item) => item.kind === "camera" && item.picture);
  if (alert.kind === "camera") {
    return seen.find((item) => alert.events.includes(item.id))
      ?? seen.find((item) => item.place === alert.place && Math.abs(item.time - alert.start) < 60)
      ?? null;
  }
  const near = seen.filter((item) =>
    item.time >= alert.start - BEFORE_ALERT_SECONDS && item.time <= alert.start + AFTER_ALERT_SECONDS);
  return near.sort((a, b) => Math.abs(a.time - alert.start) - Math.abs(b.time - alert.start))[0] ?? null;
}

export function ago(start, now) {
  const minutes = Math.max(0, Math.round((now - start) / 60));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} ${minutes === 1 ? "minute" : "minutes"} ago`;
  const hours = Math.round(minutes / 60);
  return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
}

export function image(source, description, missing) {
  const picture = make("img", { src: source, alt: description, loading: "lazy" });
  picture.addEventListener("error", () => picture.replaceWith(make("p", { textContent: missing })));
  return picture;
}

export function describe(item) {
  if (item.kind === "protection") return item.what;
  if (item.kind !== "camera") return capital(devices(item.count));
  if (item.name) return item.name;
  if (item.what === "Movement") return "Movement";
  return `Unknown ${readable(item.what)}`;
}

export function detail(item) {
  return [
    item.place && capital(readable(item.place)),
    item.plate && `plate ${item.plate}`,
    item.distance && DISTANCES[item.distance][1].toLowerCase(),
    item.held && "held by silent mode",
  ].filter(Boolean).join(", ");
}

/** The bar above the cameras while an alert is open. Its picture is shown in the camera's own window. */
function alertBar(alert, others, status, seen, activity, actions) {
  const read = seen?.plate ?? activity.find((item) => item.plate && alert.events?.includes(item.id))?.plate;
  const together = others.filter((one) => alert.kind !== "incident" || one.start >= alert.start - JOINED_SECONDS);
  const heard = [alert, ...together].filter((one) => ["wifi", "bluetooth"].includes(one.kind)).map((device) => {
    const count = device.signals ?? device.count;
    return make("span", {}, `${device.kind === "wifi" ? "Wi-Fi" : "Bluetooth"} `, distanceMark(device.distance, count > 1 ? `, ${count} signals` : ""));
  });
  const facts = make("p", { className: "facts" },
    make("span", { textContent: `${clockTime(alert.start)}, ${ago(alert.start, status.time)}` }),
    alert.kind === "incident" ? make("span", { textContent: `Score: ${scoreLine(alert)}` }) : null,
    read ? plate(read) : null, ...heard,
    alert.night === false ? null : make("span", { textContent: "Call the police before anyone goes out there" }));

  const buttons = make("div", { className: "actions" });
  if (seen?.clip) {
    const play = make("button", { type: "button", textContent: "Play the clip" });
    play.addEventListener("click", () => actions.playClip(seen));
    buttons.append(play);
  }
  if (alert.kind === "incident") {
    const more = make("button", { type: "button", className: seen?.clip ? "quiet" : "", textContent: "See the timeline" });
    more.addEventListener("click", () => actions.openIncident(alert.id));
    buttons.append(more);
  }
  const mark = make("button", { type: "button", className: "quiet", textContent: "Mark as seen" });
  const problem = make("p", { className: "error" });
  mark.addEventListener("click", async () => {
    mark.disabled = true;
    try {
      await actions.seen();
    } catch (error) {
      problem.textContent = error.message;
      mark.disabled = false;
    }
  });
  buttons.append(mark);
  return make("section", { className: "now alerting" },
    make("div", {}, make("h1", { textContent: alertTitle(alert) }), facts,
      alert.detail ? make("p", { className: "facts", textContent: alert.detail }) : null, problem), buttons);
}

function quietBar(status, activity) {
  const held = Object.keys(status.alerts).length || activity.filter((item) => item.held).length;
  const newest = activity[0];
  const text = status.silent
    ? (held ? "Alerts are being held back" : "Nothing has been held back")
    : "No open alerts";
  return make("section", { className: "now" }, make("div", {},
    make("h1", { textContent: text }),
    make("p", { className: "facts", textContent: newest
      ? `Last activity at ${clockTime(newest.time)}: ${describe(newest).toLowerCase()}${newest.place ? `, ${readable(newest.place)}` : ""}`
      : "Nothing seen in the last 24 hours" })));
}

function logList(items, count, about = detail) {
  return items.length
    ? make("ol", { className: "log" }, ...items.slice(0, count).map((item) => make("li", {},
      make("time", { textContent: clockTime(item.time) }),
      make("span", {}, describe(item), make("small", { textContent: about(item) })))))
    : make("p", { className: "hint", textContent: "Nothing in the last 24 hours." });
}

/** What the Watch page is about right now: the open alert, and what a camera saw of it. */
export function currentAlert(status, activity) {
  const alert = status.silent ? null : newestAlert(status.alerts);
  return { alert, seen: alert && pictureFor(alert, activity) };
}

/** Draw what goes around the cameras. The caller only calls this when something has changed. */
export function drawWatch(now, history, status, { cameras, activity, overview }, actions) {
  const { alert, seen } = currentAlert(status, activity);
  const others = alert
    ? Object.entries(status.alerts).filter(([kind]) => kind !== alert.kind).map(([kind, other]) => ({ ...other, kind }))
    : [];
  now.replaceChildren(alert ? alertBar(alert, others, status, seen, activity, actions) : quietBar(status, activity));
  history.replaceChildren(
    dayChart(overview, status.time, alert?.start),
    weekChart(overview, status.time),
    ...(status.windows || status.nas ? [] : [nearbyChart(overview)]),
    systemsCheck(status, overview, cameras),
    make("section", { className: "panel" }, make("h2", { textContent: "Log" }), logList(activity, 7)));
}

/** Under the cameras on their own page: how each one is doing, and what it saw. */
export function drawByCamera(root, status, { cameras, activity, overview }) {
  root.replaceChildren(...cameras.map((camera) => make("section", { className: "panel" },
    make("h2", { textContent: capital(readable(camera.name)) }),
    cameraCheck(camera, status, overview),
    logList(activity.filter((item) => item.kind === "camera" && item.place === camera.name), 4,
      (item) => (item.plate ? `Plate ${item.plate}` : "")))));
}

const STATUSES = { known: null, unfamiliar: "Unfamiliar", no_plate: "Unknown" };

export function drawVehicles(root, vehicles, openPlate) {
  const plateButton = (text) => {
    const open = make("button", { type: "button", className: "plate", textContent: text, title: "Everything about this plate" });
    open.addEventListener("click", () => openPlate(text));
    return open;
  };
  const row = (vehicle) => {
    const looks = [vehicle.color, vehicle.make, vehicle.model].filter(Boolean).map(readable).join(" ");
    const kind = [
      vehicle.type && readable(vehicle.type),
      vehicle.trailer && vehicle.trailer !== "none" && (vehicle.trailer === "livestock" ? "livestock trailer" : "trailer"),
      vehicle.infrared && "night picture, no color",
    ].filter(Boolean).join(", ");
    const who = make("td", { textContent: vehicle.known_name ?? STATUSES[vehicle.status] });
    who.className = vehicle.status === "unfamiliar" ? "who unfamiliar" : "who";
    return make("tr", {},
      make("td", {}, image(vehicle.picture, "", "No photo")),
      make("td", {}, vehicle.plate ? plateButton(vehicle.plate) : "Not readable"),
      make("td", {}, capital(looks || readable(vehicle.type ?? vehicle.label)), make("small", { textContent: capital(looks ? kind : kind.replace(readable(vehicle.type ?? ""), "").replace(/^, /, "")) })),
      make("td", {}, new Date(vehicle.start_time * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }),
        make("small", { textContent: capital(readable(vehicle.camera)) })),
      who);
  };
  const head = ["Photo", "Plate", "Vehicle", "Seen", "Who"].map((text) => make("th", { scope: "col", textContent: text }));
  root.replaceChildren(make("h2", { textContent: "Latest vehicles" }), vehicles.length
    ? make("table", { className: "vehicles" }, make("thead", {}, make("tr", {}, ...head)), make("tbody", {}, ...vehicles.map(row)))
    : make("p", { className: "hint", textContent: "No vehicles logged yet." }));
}
