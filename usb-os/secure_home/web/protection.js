// "Camera protection" on the Nearby page: attacks, copied networks and quiet cameras.
import { clockTime, make, readable } from "./watch.js";

const STATES = {
  watching: "Watching the camera network for attacks and jamming.",
  learning: "Learning how the camera network normally sounds. This takes a few minutes, and jamming can't be noticed until then.",
  weak: "The camera network is too faint here to notice jamming. Attacks and copies are still noticed. Move the USB adapter closer.",
  "not heard": "The camera network isn't heard. The adapter hears 2.4 GHz only, and the network has to be in range.",
  "no network": "No camera network to protect yet.",
  "no adapter": "The USB Wi-Fi adapter isn't found, so attacks and jamming can't be noticed.",
  starting: "Starting.",
};
const CAMERA_STATES = {
  ok: "Connected",
  weak: "Weak signal",
  quiet: "Quiet",
  waiting: "Not heard yet",
  "network down": "Camera network is off",
};
const MAX_EVENTS = 20;

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const dayAndTime = (seconds) =>
  new Date(seconds * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });

function table(rows, empty) {
  const cells = rows.length ? rows : [[empty]];
  return make("table", { className: "notes" }, make("tbody", {}, ...cells.map((row) =>
    make("tr", {}, ...row.map((cell) => make("td", {}, cell))))));
}

function cameraRow(camera) {
  const about = [
    camera.last && camera.state !== "ok" && `last heard ${dayAndTime(camera.last)}`,
    camera.battery !== null && `battery ${camera.battery}%`,
  ].filter(Boolean).join(", ");
  const state = make("span", { textContent: CAMERA_STATES[camera.state] });
  if (camera.state === "quiet" || camera.state === "weak") state.className = "unfamiliar";
  const note = camera.reason ?? (camera.state === "quiet" ? "Not heard since this computer started." : "");
  return [
    make("span", {}, capital(readable(camera.name)), make("small", { textContent: capital(about) })),
    make("span", {}, state, make("small", { textContent: note })),
  ];
}

function eventRow(event) {
  const ended = event.end === null ? " until now" : event.end - event.start >= 60 ? ` to ${clockTime(event.end)}` : "";
  const more = [event.distance, event.outcome === "silent" && "held by silent mode"].filter(Boolean).join(", ");
  return [
    dayAndTime(event.start) + ended,
    make("span", {}, event.title, make("small", { textContent: [event.detail, more && `${capital(more)}.`].filter(Boolean).join(" ") })),
  ];
}

/** act(action, body) sends a change and draws the page again. */
export function drawProtection(root, data, act) {
  const problem = make("p", { className: "error" });
  const change = async (action, body) => {
    problem.textContent = "";
    try {
      await act(action, body);
    } catch (error) {
      problem.textContent = error.message;
    }
  };
  const button = (label, action, body) => {
    const element = make("button", { type: "button", className: "quiet", textContent: label });
    element.addEventListener("click", () => change(action, body));
    return element;
  };

  const parts = [
    make("h2", { textContent: "Camera protection" }),
    make("p", { textContent: data.enabled ? STATES[data.state] : "Turned off, together with the Wi-Fi watch." }),
    make("h3", { textContent: "Cameras" }),
    table(data.cameras.map(cameraRow), "None heard yet. They show up here once they have joined the Wi-Fi."),
    make("p", { className: "hint", textContent: "Battery cameras sleep, so a quiet camera raises an alert only if it went quiet during an attack, or at night with an unknown device near." }),
  ];

  if (data.unconfirmed.length) {
    parts.push(
      make("h3", { textContent: "Using your camera network's name" }),
      make("p", { className: "hint", textContent: "Compare the address with the label on your access point or repeater. Mark it only if it is yours." }),
      table(data.unconfirmed.map((one) => [
        `${one.address}, ${one.signal} dBm`, button("This is mine", "trust", { address: one.address }),
      ])),
    );
  }

  parts.push(make("h3", { textContent: "Log" }),
    table(data.events.slice(0, MAX_EVENTS).map(eventRow), "Nothing logged."),
    make("p", { className: "hint", textContent: `Kept for ${data.keep_days} days. Hotspots are logged without their name or address.` }));

  parts.push(make("h3", { textContent: "Camera network" }));
  if (data.made_here) {
    parts.push(make("p", { textContent: `This computer makes "${data.made_here}", so it is protected without setting anything up.` }));
  }
  const name = make("input", { name: "network", maxLength: 32, autocomplete: "off", value: data.network });
  const form = make("form", {},
    make("label", {}, data.made_here ? "Name of another network to protect" : "Name of the Wi-Fi the cameras use", name),
    make("button", { textContent: "Save" }));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    change("network", { network: name.value });
  });
  parts.push(form, problem);
  if (data.access_points.length) {
    parts.push(table(data.access_points.map((address) => [
      `Yours: ${address}`, button("Remove", "distrust", { address }),
    ])));
  }
  root.replaceChildren(...parts);
}
