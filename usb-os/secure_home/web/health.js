// The Health page: how each camera, its video and this computer are doing, and how the past
// week went. The words come from the server, because the phone messages use the same ones.

import { checkList, panel, plural, say } from "./charts.js";
import { capital, clockTime, make, readable } from "./watch.js";

const SLOT_HOURS = 4;
const SLOTS = (7 * 24) / SLOT_HOURS;
const DAY_SLOTS = 24 / SLOT_HOURS;

const minus = (number) => String(number).replace("-", "\u2212");
const fahrenheit = (celsius) => Math.round((celsius * 9) / 5 + 32);
const degrees = (celsius) => `${minus(celsius)} °C (${minus(fahrenheit(celsius))} °F)`;

/** The past week in slots of four hours, each with the values measured in it. */
function slots(points, now) {
  const end = new Date(now * 1000);
  end.setMinutes(0, 0, 0);
  end.setHours(end.getHours() - (end.getHours() % SLOT_HOURS) + SLOT_HOURS);
  const first = end.getTime() / 1000 - SLOTS * SLOT_HOURS * 3600;
  const found = Array.from({ length: SLOTS }, (_, index) => ({ start: first + index * SLOT_HOURS * 3600, values: [] }));
  for (const [time, value] of points) {
    const slot = found[Math.floor((time - first) / (SLOT_HOURS * 3600))];
    if (slot && value !== null) slot.values.push(value);
  }
  return found;
}

const when = ({ start }) => {
  const day = new Date(start * 1000).toLocaleDateString([], { weekday: "long" });
  return `${day}, ${clockTime(start)} to ${clockTime(start + SLOT_HOURS * 3600)}`;
};

function axis(week) {
  const days = week.filter((_, index) => index % DAY_SLOTS === 0);
  return make("div", { className: "columns-axis days" }, ...days.map(({ start }) =>
    make("span", { textContent: new Date((start + 12 * 3600) * 1000).toLocaleDateString([], { weekday: "short" }) })));
}

function chart(title, summary, description, week, draw) {
  const columns = week.map((slot) => say(make("span"), `${when(slot)}: ${slot.values.length ? draw.words(slot.values) : "not measured"}`));
  week.forEach(({ values }, index) => { if (values.length) columns[index].append(draw.mark(values)); });
  const plot = make("div", { className: "columns-chart health-chart", role: "img", ariaLabel: `${title}, past 7 days. ${description}` }, ...columns, ...(draw.lines ?? []));
  return panel(title, summary, plot, axis(week), draw.key ? make("p", { className: "key", textContent: draw.key }) : null);
}

function batteryChart(points, now) {
  const week = slots(points.map(([time, battery]) => [time, battery]), now);
  const all = week.flatMap(({ values }) => values);
  if (!all.length) return null;
  const summary = `Lowest ${Math.min(...all)}%, now ${all.at(-1)}%`;
  return chart("Battery", summary, summary, week, {
    words: (values) => `${Math.min(...values)}%`,
    mark: (values) => {
      const bar = make("i");
      bar.style.height = `${Math.min(...values)}%`;
      return bar;
    },
  });
}

/** Each slot from its coldest to its warmest, against the lines where something changes. */
function heatChart(title, points, now, lines) {
  const week = slots(points, now);
  const all = week.flatMap(({ values }) => values);
  if (!all.length) return null;
  const shown = lines.filter(({ always, at }) => always || (at >= Math.min(...all) - 15 && at <= Math.max(...all) + 15));
  const marks = shown.map(({ at }) => at);
  const low = Math.min(...all, ...marks) - 3;
  const high = Math.max(...all, ...marks) + 3;
  const place = (value) => (100 * (value - low)) / (high - low);
  const summary = `${degrees(Math.min(...all))} to ${degrees(Math.max(...all))}`;
  return chart(title, summary, summary, week, {
    words: (values) => {
      const [from, to] = [Math.min(...values), Math.max(...values)];
      return from === to ? degrees(from) : `${degrees(from)} to ${degrees(to)}`;
    },
    mark: (values) => {
      const bar = make("i", { className: "heat" });
      bar.style.bottom = `${place(Math.min(...values))}%`;
      bar.style.height = `${place(Math.max(...values)) - place(Math.min(...values))}%`;
      return bar;
    },
    key: shown.length ? `Dashed: ${shown.map(({ at, text }) => `${degrees(at)}, ${text}`).join("; ")}` : null,
    lines: shown.map(({ at }) => {
      const line = make("b");
      line.style.bottom = `${place(at)}%`;
      return line;
    }),
  });
}

function weather({ camera: [coldest, hottest], charge: [freezing], room: [cold, hot] }, nas) {
  const rows = [
    [`Below ${degrees(freezing)}`, "The camera works, but its battery can't charge, not even from the solar panel."],
    [`Below ${degrees(coldest)}`, "The camera may switch off until it warms up."],
    [`Above ${degrees(hottest)}`, "The battery stops charging and the camera may switch off. Shade helps."],
    // Those are for the laptop. A TrueNAS watches its own temperature.
    ...nas ? [] : [[`Room below ${degrees(cold)} or above ${degrees(hot)}`, "Outside what Asus gives for its laptops. Keep the computer indoors and its vents free."]],
  ];
  return make("section", {},
    make("h2", { textContent: "Cold and heat" }),
    make("table", { className: "notes" }, make("tbody", {}, ...rows.map((cells) =>
      make("tr", {}, ...cells.map((text) => make("td", { textContent: text })))))),
    make("p", { className: "hint", textContent: "The camera limits are TP-Link's for the C410 and C425. Bring a cold camera indoors and let it warm up before you charge it. A camera's temperature is measured inside its battery, only when the camera is awake anyway." }));
}

function group(title, rows, ...more) {
  return make("section", {}, make("h2", { textContent: title }), checkList(rows), ...more);
}

export function drawHealth(root, { time, cameras, computer, copies = [], history, processor, limits }, nas) {
  if (!time) {
    root.replaceChildren(make("h1", { textContent: "Health" }), make("p", { className: "hint", textContent: "Checking. This takes about a minute after a start." }));
    return;
  }
  const rows = [...Object.values(cameras).flat(), ...computer, ...copies];
  const bad = rows.filter(({ good }) => good === false).length;
  const noted = rows.filter(({ good }) => good === null).length;
  const heading = make("section", { className: bad ? "now alerting" : "now" }, make("div", {},
    make("h1", { textContent: bad ? `${plural(bad, "thing needs", "things need")} attention` : "Everything works" }),
    make("p", { className: "facts", textContent: `Checked at ${clockTime(time)}${noted ? `, ${plural(noted, "thing")} worth knowing` : ""}` })));
  const [coldest, hottest] = limits.camera;
  const boxes = Object.entries(cameras).map(([name, checks]) => {
    const points = history[name] ?? [];
    return group(capital(readable(name)), checks,
      batteryChart(points, time),
      heatChart("Temperature", points.map(([at, , heat]) => [at, heat]), time, [
        { at: limits.charge[0], text: "no charging below it", always: true },
        { at: coldest, text: "coldest it is made for" },
        { at: hottest, text: "hottest it is made for" },
      ]));
  });
  root.replaceChildren(heading, make("div", { className: "health" }, ...boxes,
    group("This computer", computer, heatChart("Processor temperature", processor, time, [])),
    copies.length ? group("Copies on the TrueNAS", copies) : "",
    weather(limits, nas)));
}
