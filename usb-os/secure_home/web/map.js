// The map on the Nearby page: how far away each device is, and more about each one.
// Only distance is measured. The left and right half keep Wi-Fi and Bluetooth apart, and a
// device keeps its spot on its side, so that a moving mark always means a changed distance.

import { between, panel, plural, say } from "./charts.js";
import { capital, clockTime, distanceMark, make, readable } from "./watch.js";

const SVG = "http://www.w3.org/2000/svg";
const KINDS = { wifi: "Wi-Fi", bluetooth: "Bluetooth" };
const RINGS = [15, 50, 150];
// The rings are spaced by ratio, because a signal can tell 10 from 20 ft but not 110 from 120.
const CLOSEST = 4;
const FARTHEST = 400;
const RADIUS = 100;
const HALF_TURN = 150;
const FULL_TURN = 330;
const GOLDEN = 0.618034;
const TRENDS = { closer: "Coming closer", away: "Moving away", steady: "Staying at the same distance" };
const TREND_WORDS = { closer: "Closer", away: "Farther", steady: "Steady" };
const WIFI_STATES = {
  "no adapter": "Wi-Fi: the USB adapter isn't found.",
  off: "Wi-Fi: turned off.",
  starting: "Wi-Fi: starting.",
};
const TRAIL_SLOTS = 40;
const SLOT_SECONDS = 15;
const WEAKEST = -100;
const STRONGEST = -30;
const CHANNELS = 13;
const HOUR = 3600;

let chosen = null;
const spots = { wifi: new Map(), bluetooth: new Map() };

function draw(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

/** The lowest free number. It stays with a device for as long as it is in range. */
function giveSpots(devices) {
  for (const [kind, taken] of Object.entries(spots)) {
    const here = devices.filter((device) => device.kind === kind);
    for (const id of taken.keys()) if (!here.some((device) => device.id === id)) taken.delete(id);
    for (const { id } of here) {
      if (taken.has(id)) continue;
      let number = 1;
      while ([...taken.values()].includes(number)) number += 1;
      taken.set(id, number);
    }
  }
}

const code = ({ kind, id }) => `${kind === "wifi" ? "W" : "B"}${spots[kind].get(id)}`;
const isKnown = ({ status }) => ["known", "yours", "equipment"].includes(status);
const byDistance = (a, b) => b.signal - a.signal;
const minus = (number) => String(number).replace("-", "\u2212");

const inSentence = (type) => (type.startsWith("Apple") ? type : type[0].toLowerCase() + type.slice(1));

function title(device) {
  if (device.name) return device.name;
  if (device.camera) return `Camera: ${capital(readable(device.camera))}`;
  if (device.status === "yours") return device.host ?? "On your Wi-Fi, not enrolled";
  return `${device.status === "learning" ? "New" : "Unknown"} ${device.type ? inSentence(device.type) : "device"}`;
}

/** Equipment that the sensor learned by itself has a name like this until the owner gives one. */
const isNamed = (device) => device.name && device.name !== `Stays put, ends ${device.ends}`;

/** What the device is, and what that is based on. It never sounds surer than it is. */
function identity(device) {
  if (device.status === "known")
    return device.kind === "wifi" && device.hides
      ? "Certain, you added it. Its address is one it made up for your Wi-Fi, so it may show as unknown when it isn't joined."
      : "Certain, you added it.";
  if (device.camera) return "Certain, it has the address of your camera.";
  if (device.status === "yours")
    return device.host ? `It is on your Wi-Fi and calls itself ${device.host}.` : "It is on your Wi-Fi, but gives no name there.";
  if (device.status === "equipment" && isNamed(device)) return "Certain, you named it.";
  if (device.type) return `Probably: ${inSentence(device.type)}. It says so itself.`;
  if (device.status === "equipment") return "Something that always stays here. It doesn't say what it is.";
  if (device.hides) return "Probably a phone, tablet or laptop, because it hides its address as they do.";
  return "Can't tell, it doesn't say.";
}

function maker(device) {
  if (device.maker) return `${device.maker}, ${device.maker_said ? "as it says itself" : "by its address"}`;
  return device.hides ? "Can't tell, it hides its address" : null;
}

function about(device) {
  const facts = [code(device), KINDS[device.kind], device.name ? device.type : null, device.maker, device.place];
  if (device.status === "equipment") facts.push("equipment that stays here");
  if (device.hides) facts.push("hides its address, as phones do");
  return facts.filter(Boolean).join(", ");
}

function likely({ likely: feet, high, limit }) {
  return feet >= limit ? `Over ${limit} ft` : `${feet} ft${high >= limit ? " or more" : ""}`;
}

function range({ low, high, limit }) {
  if (low >= limit) return `over ${limit} ft`;
  return high >= limit ? `${low} ft to over ${limit} ft` : `${low} to ${high} ft`;
}

function duration(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return "Under a minute";
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const radius = (feet) =>
  (RADIUS * Math.log(Math.min(FARTHEST, Math.max(CLOSEST, feet)) / CLOSEST)) / Math.log(FARTHEST / CLOSEST);

function point(feet, angle) {
  const turn = (angle * Math.PI) / 180;
  return [radius(feet) * Math.cos(turn), radius(feet) * Math.sin(turn)];
}

/** Spreads marks evenly, whatever their number. It has nothing to do with direction. */
function angleOf(kind, number, alone) {
  const share = (number * GOLDEN) % 1;
  const [middle, turn] = alone ? [90, FULL_TURN] : [kind === "wifi" ? 180 : 0, HALF_TURN];
  return middle + (share - 0.5) * turn;
}

function markShape(status) {
  if (status === "unknown") return draw("rect", { x: -3.5, y: -3.5, width: 7, height: 7, rx: 1.2 });
  if (status === "learning") return draw("rect", { x: -3, y: -3, width: 6, height: 6, rx: 1 });
  return draw("circle", { r: status === "known" ? 3.4 : 2.6 });
}

function marker(device, alone, pick) {
  const angle = angleOf(device.kind, spots[device.kind].get(device.id), alone);
  const [x, y] = point(device.estimate.likely, angle);
  const [fromX, fromY] = point(device.estimate.low, angle);
  const [toX, toY] = point(device.estimate.high, angle);
  const toLeft = x < 0;
  const text = draw("text", { x: (toLeft ? -1 : 1) * (device.id === chosen ? 11 : 6), y: 2, "text-anchor": toLeft ? "end" : "start" });
  text.textContent = device.name && device.name.length <= 12 ? device.name : code(device);
  const group = draw("g", { class: `device is-${device.status}${device.id === chosen ? " chosen" : ""}` },
    draw("g", { transform: `translate(${x} ${y})` }, draw("circle", { r: 9, class: "target" }), markShape(device.status), text));
  group.addEventListener("click", () => pick(device.id));
  say(group, `${title(device)}, ${code(device)}: ${likely(device.estimate)}, could be ${range(device.estimate)}`);
  const line = draw("line", { x1: fromX, y1: fromY, x2: toX, y2: toY, class: device.id === chosen ? "off chosen" : "off" });
  return { line, group };
}

function rings(place, devices, changing, pick) {
  const alone = place !== null;
  const svg = draw("svg", { viewBox: "-108 -108 216 216", class: "rings", role: "img",
    "aria-label": `Distances from ${place ?? "this computer"}. The list beside it has the same numbers.` });
  for (const feet of [...RINGS, FARTHEST]) svg.append(draw("circle", { r: radius(feet), class: "ring" }));
  if (!alone) {
    svg.append(draw("line", { x1: 0, y1: -RADIUS, x2: 0, y2: RADIUS, class: "middle" }));
    for (const [kind, x] of [["wifi", -106], ["bluetooth", 106]]) {
      const name = draw("text", { x, y: -101, class: "side", "text-anchor": x < 0 ? "start" : "end" });
      name.textContent = KINDS[kind];
      svg.append(name);
    }
  }
  changing.forEach((signal, index) => {
    const [x, y] = point(signal.estimate.likely, angleOf("bluetooth", index + 0.5 / GOLDEN, alone));
    svg.append(say(draw("circle", { cx: x, cy: y, r: 1.8, class: "changing" }),
      `${signal.type ?? "Phone or other device"} that keeps changing its address: ${likely(signal.estimate)}, could be ${range(signal.estimate)}`));
  });
  // Unknown ones last, so that they lie on top.
  const marks = [...devices].sort((a, b) => isKnown(b) - isKnown(a)).map((device) => marker(device, alone, pick));
  svg.append(...marks.map(({ line }) => line), ...marks.map(({ group }) => group));
  for (const feet of RINGS) {
    const text = draw("text", { x: 0, y: radius(feet) + 2, class: "feet", "text-anchor": "middle" });
    text.textContent = `${feet} ft`;
    svg.append(text);
  }
  svg.append(draw("circle", { r: 2, class: "here" }));
  return make("figure", {}, svg, make("figcaption", { textContent: place ?? "This computer is in the middle" }));
}

function trailChart({ trail }) {
  const columns = Array.from({ length: TRAIL_SLOTS }, () => make("span"));
  for (const [seconds, signal] of trail) {
    const column = columns[TRAIL_SLOTS - 1 - Math.floor(seconds / SLOT_SECONDS)];
    if (!column || column.firstChild) continue;
    const bar = make("i");
    bar.style.height = `${Math.min(100, Math.max(4, (100 * (signal - WEAKEST)) / (STRONGEST - WEAKEST)))}%`;
    column.append(bar);
    say(column, `${seconds < 60 ? `${seconds} seconds` : duration(seconds)} ago: ${minus(signal)} dBm`);
  }
  return make("div", {},
    make("div", { className: "columns-chart trail", role: "img", ariaLabel: "Signal strength in the last 10 minutes. Higher is closer." }, ...columns),
    make("div", { className: "trail-axis" }, make("span", { textContent: "10 min ago" }), make("span", { textContent: "Signal, higher is closer" }), make("span", { textContent: "Now" })));
}

function details(device, actions) {
  const facts = {
    "What it is": identity(device),
    Distance: `Most likely ${likely(device.estimate).toLowerCase()}, could be ${range(device.estimate)}`,
    Movement: TRENDS[device.trend] ?? "Not enough signals yet to tell",
    Signal: `${minus(device.signal)} dBm`,
    "In range for": duration(device.seconds),
    "Last heard": device.last < 20 ? "Just now" : `${duration(device.last)} ago`,
    "Made by": maker(device),
    "Address ends in": device.ends,
  };
  const list = make("dl", {}, ...Object.entries(facts).filter(([, text]) => text)
    .flatMap(([name, text]) => [make("dt", { textContent: name }), make("dd", { textContent: text })]));
  const button = (label, run) => {
    const element = make("button", { type: "button", className: "quiet", textContent: label });
    element.addEventListener("click", () => run(device));
    return element;
  };
  const action = device.status === "yours" && !device.camera ? button("Enroll", actions.enroll)
    : device.kind === "bluetooth" && device.status !== "known" ? button(isNamed(device) ? "Rename" : "Name this device", actions.name) : null;
  return make("div", { className: "details" }, trailChart(device), list, action);
}

function row(device, pick, actions) {
  const open = device.id === chosen;
  const mark = draw("svg", { viewBox: "-5 -5 10 10", class: `device is-${device.status}`, "aria-hidden": "true" }, markShape(device.status));
  const button = make("button", { type: "button", className: "row", ariaExpanded: String(open) }, mark,
    make("span", { className: "what" }, title(device), make("small", { textContent: about(device) })),
    make("span", { className: "far" }, distanceMark(device.distance, `, ${likely(device.estimate).toLowerCase()}`),
      make("small", { textContent: TREND_WORDS[device.trend] ?? "" })));
  button.dataset.id = device.id;
  button.addEventListener("click", () => pick(device.id));
  return make("li", {}, button, open ? details(device, actions) : null);
}

function summary({ devices, changing }) {
  if (!devices.length && !changing.length) return "No devices in range.";
  const count = (status) => devices.filter((device) => device.status === status).length;
  const known = devices.filter(isKnown).length;
  const parts = [
    `${count("unknown") || "No"} unknown`,
    count("learning") && `${count("learning")} new`,
    `${known} recognized`,
    changing.length && `${plural(changing.length, "other signal")} from phones that keep changing their address`,
  ];
  return `${parts.filter(Boolean).join(", ")}.`;
}

/** One sentence for each thing that the server concluded from the signals. */
function conclusion(insight, devices) {
  const name = () => {
    const device = devices.find(({ id }) => id === insight.device);
    return device ? code(device) : "An unknown device";
  };
  switch (insight.what) {
    case "closer":
      return `${name()} is coming closer, now about ${insight.feet} ft away.`;
    case "camera":
      return `${capital(readable(insight.camera))} noticed movement at ${clockTime(insight.time)}, within 5 minutes of ${name()} coming into range.`;
    case "both":
      return "Something unknown came into range by Wi-Fi and by Bluetooth within 2 minutes. Two sensors that agree mean more than one.";
    case "unusual":
      return `More unknown ${KINDS[insight.kind]} signals than usual at this hour: ${insight.now} now, normally ${insight.usual ? `up to ${insight.usual}` : "none"}.`;
    case "stays":
      return `${name()} has stayed at the same distance for ${duration(insight.seconds)}. If it is yours, choose it and name it, so that it no longer counts as unknown.`;
    case "learning":
      return `Learning what is normal at this hour: ${insight.days} of ${insight.needed} days so far.`;
    default:
      return null;
  }
}

const SERIOUS = ["closer", "camera", "both", "unusual"];

function conclusions({ insights, devices }) {
  const lines = insights.map((insight) => [SERIOUS.includes(insight.what), conclusion(insight, devices)]).filter(([, text]) => text);
  if (!lines.some(([serious]) => serious)) lines.unshift([false, "Nothing stands out right now."]);
  return make("ul", { className: "insights" }, ...lines.map(([serious, text]) => make("li", { className: serious ? "serious" : "", textContent: text })));
}

function problems({ wifi, bluetooth, offline }) {
  const lines = [WIFI_STATES[wifi.state]];
  if (bluetooth.state === "stopped") lines.push("Bluetooth: the sensor isn't running.");
  else if (bluetooth.problem) lines.push("Bluetooth: not working, see the Bluetooth part of this page.");
  else if (bluetooth.state === "learning")
    lines.push(`Bluetooth is learning what always stays here, ${Math.floor(bluetooth.learned * 100)}% done. Until then a device it doesn't know is called new, not unknown.`);
  lines.push(...offline.filter(Boolean).map((place) => `${place}: the sensor is offline.`));
  return lines.filter(Boolean).map((text) => make("p", { className: "hint", textContent: text }));
}

function key() {
  const sample = (status, text) =>
    make("span", {}, draw("svg", { viewBox: "-5 -5 10 10", class: `device is-${status}` }, markShape(status)), text);
  return make("p", { className: "key" }, sample("unknown", "Unknown"), sample("known", "Person you added"),
    sample("yours", "Yours"), sample("learning", "New"),
    make("span", {}, draw("svg", { viewBox: "-5 -5 10 10" }, draw("circle", { r: 1.8, class: "changing" })), "Changes its address"));
}

function dayChart({ wifi, bluetooth }, now) {
  const end = new Date(now * 1000).setMinutes(0, 0, 0) / 1000;
  const hours = Array.from({ length: 24 }, (_, index) => end - (23 - index) * HOUR);
  const lanes = Object.entries({ wifi: wifi.hours, bluetooth: bluetooth.hours });
  const highest = Math.max(1, ...lanes.flatMap(([, found]) => found.map(([, most]) => most)));
  const rows = lanes.flatMap(([kind, found]) => {
    // Half-hour time zones start their hours elsewhere, so the nearest one is used.
    const at = (start) => found.find(([time]) => Math.abs(time - start) < HOUR / 2 + 1);
    const most = Math.max(0, ...found.map(([, count]) => count));
    return [
      make("span", { className: "lane-name" }, make("b", { textContent: most }), KINDS[kind]),
      make("div", { className: "lane", role: "img", ariaLabel: `${KINDS[kind]}: at most ${plural(most, "device")} at once in 24 hours` },
        ...hours.map((start) => {
          const [, count = 0, unknown = 0] = at(start) ?? [];
          const bar = make("i");
          bar.style.height = `${(100 * count) / highest}%`;
          const words = at(start) ? `${count} at once, ${unknown} not recognized` : "not listening";
          return say(make("span", {}, count ? bar : null), `${KINDS[kind]}, ${between(new Date(start * 1000).getHours())}: ${words}`);
        })),
    ];
  });
  const axis = make("div", { className: "axis" }, ...hours.map((start) => {
    const hour = new Date(start * 1000);
    return make("span", { textContent: hour.getHours() % 6 === 0 ? hour.toLocaleTimeString([], { hour: "numeric" }) : "" });
  }));
  return panel("Most devices at once", "In each of the last 24 hours.", make("div", { className: "lanes" }, ...rows, make("span"), axis));
}

function channelChart({ state, networks, channel }) {
  const counts = Array.from({ length: CHANNELS }, (_, index) => networks[index + 1] ?? 0);
  const total = counts.reduce((sum, count) => sum + count, 0);
  const highest = Math.max(1, ...counts);
  const shared = channel ? counts[channel - 1] : 0;
  const text = state !== "listening" ? "The Wi-Fi adapter isn't listening." : channel
    ? `Your cameras use channel ${channel}, with ${shared ? plural(shared, "other network") : "no other network"} on it.`
    : `${plural(total, "network")} in range.`;
  const columns = counts.map((count, index) => {
    const bar = make("i", { className: index + 1 === channel ? "own" : "" });
    bar.style.height = `${(100 * count) / highest}%`;
    return say(make("span", {}, count ? bar : null), `Channel ${index + 1}: ${count ? plural(count, "other network") : "no other network"}`);
  });
  const axis = make("div", { className: "columns-axis days" }, ...counts.map((_, index) =>
    make("span", { className: index + 1 === channel ? "own" : "", textContent: index + 1 })));
  return panel("Wi-Fi networks around you, by channel", text,
    make("div", { className: "columns-chart", role: "img", ariaLabel: text }, ...columns), axis,
    make("p", { className: "key", textContent: `${total ? `The tallest bar is ${highest}. ` : ""}Many networks on your channel can slow the cameras down. Names aren't kept.` }));
}

/** actions: enroll(device) and name(device) open the form for it. */
export function drawMap(root, data, actions) {
  const pick = (id) => {
    chosen = chosen === id ? null : id;
    drawMap(root, data, actions);
  };
  giveSpots(data.devices);
  const focused = root.contains(document.activeElement) ? document.activeElement.dataset.id : null;
  const scrolled = root.querySelector(".devices")?.scrollTop ?? 0;
  const maps = data.places.map((place) => rings(place,
    data.devices.filter((device) => device.place === place),
    data.changing.filter((signal) => signal.place === place), pick));
  const listed = [...data.devices].sort((a, b) => isKnown(a) - isKnown(b) || byDistance(a, b));
  const list = make("ul", { className: "devices" }, ...listed.map((device) => row(device, pick, actions)));
  if (!listed.length) list.append(make("li", { textContent: "No devices in range." }));
  const left = make("div", { className: "maps" }, make("div", { className: "figures" }, ...maps), key(),
    make("p", { className: "hint", textContent: "Only the distance from the middle means something. One receiver can't tell direction, so a mark's place around the circle doesn't show where a device is. The line through a mark shows how far off the distance can be." }));
  const right = make("div", { className: "found" }, ...problems(data), list,
    make("p", { className: "hint", textContent: `Wi-Fi signals weaker than ${minus(data.wifi.weakest)} dBm are left out. You can change that under Wi-Fi log. What you see here about an unknown device is forgotten soon after it leaves. The logs keep only when it came and how near.` }));
  const map = panel("Devices around you", summary(data), conclusions(data), make("div", { className: "map" }, left, right));
  root.replaceChildren(map, make("div", { className: "map-charts" }, dayChart(data, data.time), channelChart(data.wifi)));
  root.querySelector(".devices").scrollTop = scrolled;
  if (focused) root.querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}
