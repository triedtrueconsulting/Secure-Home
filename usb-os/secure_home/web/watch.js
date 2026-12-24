// The Watch page: the open alert, the latest picture from each camera, and recent activity.

import { dayChart, nearbyChart, systemsCheck, weekChart } from "./charts.js";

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

/** The roof from the logo, stacked higher as a device gets closer. Always beside the word. */
export function distanceMark(distance, more = "") {
  if (!DISTANCES[distance]) return make("span", { textContent: `Distance not known${more}` });
  const [lit, word] = DISTANCES[distance];
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("class", "rafters");
  svg.setAttribute("aria-hidden", "true");
  for (let row = 0; row < 3; row++) {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", `M4 ${30 - row * 9} 16 ${21 - row * 9} 28 ${30 - row * 9}`);
    if (row < lit) path.setAttribute("class", "lit");
    svg.append(path);
  }
  return make("span", { className: "distance" }, svg, `${word}${more}`);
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
  if (incident && Object.values(rest).every((alert) => alert.start <= incident.end + JOINED_SECONDS)) {
    return { kind: "incident", ...incident };
  }
  const open = Object.entries(alerts).map(([kind, alert]) => ({ ...alert, kind }));
  return open.sort((a, b) => b.start - a.start)[0] ?? null;
}

export function alertTitle(alert) {
  if (alert.kind === "incident") return alert.place ? `${alert.title} at ${alert.place}` : alert.title;
  const place = alert.place ? readable(alert.place) : "this computer";
  if (alert.kind === "protection") return alert.title;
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

function describe(item) {
  if (item.kind === "protection") return item.what;
  if (item.kind !== "camera") return capital(devices(item.count));
  if (item.name) return item.name;
  if (item.what === "Movement") return "Movement";
  return `Unknown ${readable(item.what)}`;
}

function detail(item) {
  return [
    item.place && capital(readable(item.place)),
    item.plate && `plate ${item.plate}`,
    item.distance && DISTANCES[item.distance][1].toLowerCase(),
    item.held && "held by silent mode",
  ].filter(Boolean).join(", ");
}

function alertPanel(alert, others, status, activity, actions) {
  const seen = pictureFor(alert, activity);
  const media = make("div", { className: "media" });
  const showPicture = () => media.replaceChildren(seen
    ? image(seen.picture, `Camera picture from ${readable(seen.place)}`, "The picture has been deleted.")
    : make("p", { textContent: "No camera picture from around that time yet." }));
  showPicture();

  const facts = make("dl");
  const fact = (name, value) => facts.append(make("div", {}, make("dt", { textContent: name }), make("dd", {}, value)));
  if (seen && alert.kind !== "camera") fact("Camera", `${capital(readable(seen.place))} at ${clockTime(seen.time)}`);
  const read = seen?.plate ?? activity.find((item) => item.plate && alert.events?.includes(item.id))?.plate;
  if (read) fact("Plate", plate(read));
  const together = others.filter((one) => alert.kind !== "incident" || one.start >= alert.start - JOINED_SECONDS);
  for (const device of [alert, ...together].filter((one) => ["wifi", "bluetooth"].includes(one.kind))) {
    const count = device.signals ?? device.count;
    fact(device.kind === "wifi" ? "Wi-Fi" : "Bluetooth",
      distanceMark(device.distance, count > 1 ? `, ${count} signals` : ""));
  }

  if (alert.kind === "incident") fact("Score", scoreLine(alert));

  const buttons = make("div", { className: "actions" });
  if (alert.kind === "incident") {
    const more = make("button", { type: "button", textContent: "See the timeline" });
    more.addEventListener("click", () => actions.openIncident(alert.id));
    buttons.append(more);
  }
  if (seen?.clip) {
    const play = make("button", { type: "button", textContent: "Play the clip" });
    play.addEventListener("click", () => {
      const playing = media.querySelector("video");
      if (playing) {
        showPicture();
        play.textContent = "Play the clip";
        return;
      }
      const video = make("video", { src: seen.clip, controls: true, autoplay: true });
      video.addEventListener("error", () => media.replaceChildren(make("p", { textContent: "The clip could not be played." })));
      media.replaceChildren(video);
      play.textContent = "Close the clip";
    });
    buttons.append(play);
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

  return make("section", { className: "alert-panel" }, media, make("div", { className: "told" },
    make("p", { className: "when", textContent: `Alert at ${clockTime(alert.start)}, ${ago(alert.start, status.time)}` }),
    make("h1", { textContent: alertTitle(alert) }),
    facts,
    alert.kind === "incident" ? make("p", { className: "hint", textContent: whyLine(alert) }) : null,
    alert.kind === "protection" ? make("p", { textContent: alert.detail }) : null,
    buttons, problem,
    alert.night === false ? null : make("p", { className: "hint", textContent: "Call the police before anyone goes out there." }),
  ));
}

function quietPanel(status, activity) {
  const held = Object.keys(status.alerts).length || activity.filter((item) => item.held).length;
  const newest = activity[0];
  const text = status.silent
    ? (held ? "Alerts are being held back" : "Nothing has been held back")
    : "No open alerts";
  return make("section", { className: "quiet-panel" },
    make("h1", { textContent: text }),
    make("p", { textContent: newest
      ? `Last activity at ${clockTime(newest.time)}: ${describe(newest).toLowerCase()}${newest.place ? `, ${readable(newest.place)}` : ""}.`
      : "Nothing seen in the last 24 hours." }));
}

function cameraCard(camera, actions) {
  const name = capital(readable(camera.name));
  const card = make("button", { type: "button", className: "camera" },
    make("span", { className: "media" }, camera.picture
      ? image(camera.picture, "", "No picture")
      : make("span", { textContent: "No picture yet" })),
    make("strong", { textContent: name }),
    make("span", { textContent: camera.time ? `Last at ${clockTime(camera.time)}` : "Nothing lately" }));
  card.addEventListener("click", () => actions.openCamera(camera.name));
  return card;
}

/** Draw the page. The caller only calls this when something has changed. */
export function drawWatch(root, status, { cameras, activity, overview }, actions) {
  const alert = status.silent ? null : newestAlert(status.alerts);
  const others = alert
    ? Object.entries(status.alerts).filter(([kind]) => kind !== alert.kind).map(([kind, other]) => ({ ...other, kind }))
    : [];
  const pictures = make("div", { className: "cameras" }, ...cameras.map((camera) => cameraCard(camera, actions)));
  const log = make("ol", { className: "log" }, ...activity.slice(0, 8).map((item) => make("li", {},
    make("time", { textContent: clockTime(item.time) }),
    make("span", {}, describe(item), make("small", { textContent: detail(item) })))));
  const none = status.mode === "screen"
    ? "The other computer's cameras are on the Recordings page."
    : status.mode === "full" && status.frigate !== "running"
      ? "Frigate is not ready yet."
      : "No cameras yet. Add them on the System page.";
  root.replaceChildren(
    alert ? alertPanel(alert, others, status, activity, actions) : quietPanel(status, activity),
    make("div", { className: "board" },
      make("div", {}, dayChart(overview, status.time), weekChart(overview, status.time),
        make("section", { className: "panel" }, make("h2", { textContent: "Latest pictures" }),
          cameras.length ? pictures : make("p", { className: "hint", textContent: none }))),
      make("div", {}, nearbyChart(overview), systemsCheck(status, overview, cameras),
        make("section", { className: "panel" }, make("h2", { textContent: "Log" }),
          activity.length ? log : make("p", { className: "hint", textContent: "Nothing logged." })))));
}

const STATUSES = { known: null, unfamiliar: "Unfamiliar", no_plate: "Unknown" };

export function drawVehicles(root, vehicles) {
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
      make("td", {}, vehicle.plate ? plate(vehicle.plate) : "Not readable"),
      make("td", {}, capital(looks || readable(vehicle.type ?? vehicle.label)), make("small", { textContent: capital(looks ? kind : kind.replace(readable(vehicle.type ?? ""), "").replace(/^, /, "")) })),
      make("td", {}, new Date(vehicle.start_time * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }),
        make("small", { textContent: capital(readable(vehicle.camera)) })),
      who);
  };
  const head = ["Photo", "Plate", "Vehicle", "Seen", "Who"].map((text) => make("th", { scope: "col", textContent: text }));
  root.replaceChildren(make("h1", { textContent: "Vehicles" }), vehicles.length
    ? make("table", { className: "vehicles" }, make("thead", {}, make("tr", {}, ...head)), make("tbody", {}, ...vehicles.map(row)))
    : make("p", { className: "hint", textContent: "No vehicles logged yet." }));
}
