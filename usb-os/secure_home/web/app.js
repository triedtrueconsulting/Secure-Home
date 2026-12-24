const REFRESH_SECONDS = 5;
// Live video is the dashboard's biggest use of power, so it stops when nobody is there.
const SLEEP_AFTER_SECONDS = 600;
const FRIGATE = "http://127.0.0.1:5000/";
const MODES = {
  full: "Full: Frigate runs here",
  lite: "Lite: Tapo clips only",
  screen: "Control screen for another computer",
};

const $ = (selector) => document.querySelector(selector);
let status = null;
let tab = "cameras";
let enrolling = null;
let bluetoothShown = false;
let powerAction = null;

async function get(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response.json();
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error((await response.json()).error);
}

/** Submit a form, showing what went wrong inside it. */
function onSubmit(form, send) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = form.querySelector(".error");
    error.textContent = "";
    try {
      await send(form.elements);
      await refresh();
    } catch (problem) {
      error.textContent = problem.message;
    }
  });
}

function button(label, action) {
  const element = document.createElement("button");
  element.className = "quiet";
  element.textContent = label;
  element.addEventListener("click", action);
  return element;
}

function fillTable(selector, rows, empty) {
  const body = $(selector);
  body.replaceChildren(
    ...(rows.length ? rows : [[empty]]).map((cells) => {
      const row = document.createElement("tr");
      for (const cell of cells) {
        const td = document.createElement("td");
        td.append(cell);
        row.append(td);
      }
      return row;
    }),
  );
}

const clockTime = (seconds) =>
  new Date(seconds * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const dayAndTime = (seconds) =>
  new Date(seconds * 1000).toLocaleString([], {
    weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });

const DISTANCE = { near: "Near", medium: "Medium distance", far: "Far" };
const SENSOR = { wifi: "Wi-Fi", bluetooth: "Bluetooth" };

/** Short enough for the bar, naming the sensor that heard it. */
function alertText() {
  if (status.silent) return "";
  return Object.entries(status.alerts).map(([kind, visit]) =>
    [`Unknown ${SENSOR[kind]} device at ${clockTime(visit.start)}`, visit.distance, visit.place].filter(Boolean).join(", "),
  ).join(" · ");
}

function showHeader() {
  const { battery } = status;
  $("#clock").textContent = clockTime(status.time);
  $("#battery").textContent = battery
    ? `${battery.percent}%${battery.charging ? "" : ", on battery"}`
    : "";
  const text = alertText();
  $("#alert").hidden = !text;
  $("#alert").textContent = `${text}. Dismiss`;
  $("#asleep-alert").textContent = text;
}

function showCameras() {
  const lite = status.mode === "lite";
  const ready = status.frigate === "running";
  $("#library").hidden = !lite;
  $("#frigate").hidden = lite || !ready;
  $("#frigate-wait").hidden = lite || ready;
  const waiting = {
    downloading: "Downloading Frigate. This happens once and can take a long time on a slow connection.",
    starting: "Frigate is starting. This can take a few minutes on a small computer.",
    "not reachable": `Cannot reach Frigate at ${status.server}. Check that the other computer is on and on this network.`,
  };
  $("#frigate-wait p").textContent = waiting[status.frigate] ?? "";
  // Load the page only while someone can see it.
  const wanted = !lite && ready && tab === "cameras" && $("#asleep").hidden;
  const frame = $("#frigate");
  if (wanted && !frame.src) frame.src = FRIGATE;
  if (!wanted && frame.src) frame.removeAttribute("src");
}

async function showLibrary() {
  const clips = await get("/api/clips");
  $("#no-clips").hidden = clips.length > 0;
  fillTable("#clips", clips.map((clip) => [
    dayAndTime(clip.start),
    clip.camera,
    `${clip.end - clip.start} s`,
    button("Play", () => {
      const player = $("#player");
      player.hidden = false;
      player.src = `/clips/${clip.camera}/${clip.start}-${clip.end}.mp4`;
      player.play();
      $("#now-playing").textContent = `${clip.camera}, ${dayAndTime(clip.start)}`;
      $("#library").scrollTop = 0;
    }),
  ]), "");
}

async function showNearby() {
  const nearby = await get("/api/nearby");
  $("#wifi-state").textContent = {
    listening: "Listening. The adapter only receives, it never connects to anything.",
    "no adapter": "No listening adapter found. Plug in the USB Wi-Fi adapter.",
    off: "Turned off.",
    starting: "Starting.",
  }[nearby.state];
  $("#wifi-now").hidden = nearby.state !== "listening";
  const devices = nearby.devices.sort((a, b) => b.signal - a.signal);
  fillTable("#devices", devices.map((device) => [
    device.name ?? (device.own_wifi ? "On your Wi-Fi, not enrolled" : "Unknown device"),
    DISTANCE[device.distance],
    device.own_wifi && !device.name
      ? button("Enroll", () => { enrolling = device.id; $("#enroll").hidden = false; $("#enroll").elements.name.focus(); })
      : "",
  ]), "Nothing in range.");
  $("#enrolled").replaceChildren(...nearby.enrolled.map((name) => {
    const item = document.createElement("li");
    item.append(name, button("Remove", async () => {
      await post("/api/nearby/forget", { name });
      await refresh();
    }));
    return item;
  }));
  if (!nearby.enrolled.length) {
    $("#enrolled").textContent = "Nobody yet. Connect the phone to the farm Wi-Fi near this computer, then choose Enroll above.";
  }
  fillTable("#visits", nearby.visits.map((visit) => [
    `${dayAndTime(visit.start)} to ${clockTime(visit.end)}`,
    `${DISTANCE[visit.distance]} from ${visit.place}, ${visit.signals} signal${visit.signals === 1 ? "" : "s"}`,
    [
      visit.night ? "at night" : "",
      visit.enrolled_nearby.length ? `with ${visit.enrolled_nearby.join(", ")}` : "",
      visit.recorded ? `marked on ${visit.camera}` : "",
    ].filter(Boolean).join(", "),
  ]), "None logged.");

  const form = $("#wifi-settings");
  if (!form.contains(document.activeElement)) {
    const { enabled, place, night_from, night_to, min_signal, keep_days, camera } = form.elements;
    enabled.checked = nearby.settings.enabled;
    place.value = nearby.settings.place;
    night_from.value = nearby.settings.night.from;
    night_to.value = nearby.settings.night.to;
    min_signal.value = nearby.settings.min_signal;
    keep_days.value = nearby.settings.keep_days;
    camera.value = nearby.settings.camera;
  }
  if (status.bluetooth && !bluetoothShown) {
    bluetoothShown = true;
    $("#bluetooth").hidden = false;
    const { mount } = await import("/bluetooth.js");
    mount($("#bluetooth"));
  }
}

async function showSystem() {
  facts("#facts", {
    Mode: MODES[status.mode],
    Frigate: status.mode === "lite" ? null : status.frigate,
    "Network address": status.address ?? "Not connected",
    Storage: `${status.disk_free_gb} GB free, ${status.disk_used_percent}% used`,
  });
  $("#phone-address").textContent = `https://${status.address ?? "secure-home.local"}:8971`;
  const network = await get("/api/camera-network");
  $("#camera-network").hidden = network.kind === "none";
  if (network.kind !== "none") showNetwork(network);
  const cameras = Object.entries(await get("/api/cameras"));
  fillTable("#tapo", cameras.map(([name, host]) => [
    name, host,
    button("Remove", async () => {
      await post("/api/cameras/remove", { name });
      await refresh();
    }),
  ]), "No Tapo cameras yet.");
  $("#streams").replaceChildren(...cameras.map(([name]) => {
    const item = document.createElement("li");
    item.textContent = `http://${status.address ?? "secure-home.local"}:8710/${name}.ts`;
    return item;
  }));
}

function facts(selector, values) {
  $(selector).replaceChildren(...Object.entries(values).filter(([, value]) => value).flatMap(([name, value]) => {
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = name;
    detail.textContent = value;
    return [term, detail];
  }));
}

function showNetwork(network) {
  $("#network-state").textContent = network.state === "active"
    ? (network.kind === "wifi" ? "On, using the built-in Wi-Fi (2.4 GHz)." : "On, through the network port.")
    : "Not running. Trying again every few seconds.";
  facts("#network-facts", { Name: network.name, Password: network.password });
  fillTable("#joined", network.connected.map((device) => [
    device.name || "Unnamed device",
    device.address,
    button("Use this address", () => {
      const { host, name } = $("#add-camera").elements;
      host.value = device.address;
      name.focus();
    }),
  ]), "Nothing has joined yet.");
  $("#network-internet").elements.allowed.checked = network.internet;
}

function sleepOrWake() {
  const asleep = status.idle_seconds >= SLEEP_AFTER_SECONDS;
  if (asleep) {
    $("#asleep time").textContent = clockTime(status.time);
    $("#player").pause();
  }
  $("#asleep").hidden = !asleep;
}

async function refresh() {
  status = await get("/api/status");
  for (const element of document.querySelectorAll("[data-mode]")) {
    element.hidden = !element.dataset.mode.split(" ").includes(status.mode);
  }
  sleepOrWake();
  showHeader();
  showCameras();
  if (!$("#asleep").hidden) return;
  if (tab === "cameras" && status.mode === "lite") await showLibrary();
  if (tab === "nearby") await showNearby();
  if (tab === "system") await showSystem();
}

async function open(name) {
  tab = name;
  for (const main of document.querySelectorAll("main")) main.classList.toggle("open", main.id === name);
  for (const item of document.querySelectorAll("nav button")) {
    item.toggleAttribute("aria-current", item.dataset.tab === name);
  }
  if (status) await refresh();
}

async function keepRefreshing() {
  try {
    await refresh();
  } catch (problem) {
    console.error(problem); // the control center is restarting
  }
  setTimeout(keepRefreshing, REFRESH_SECONDS * 1000);
}

for (const item of document.querySelectorAll("nav button")) {
  item.addEventListener("click", () => open(item.dataset.tab));
}
onSubmit($("#enroll"), async ({ name, agreed }) => {
  await post("/api/nearby/enroll", { id: enrolling, name: name.value, agreed: agreed.checked });
  $("#enroll").reset();
  $("#enroll").hidden = true;
});
$("#enroll-cancel").addEventListener("click", () => { $("#enroll").hidden = true; });
onSubmit($("#wifi-settings"), async ({ enabled, place, night_from, night_to, min_signal, keep_days, camera }) => {
  await post("/api/nearby/settings", {
    enabled: enabled.checked,
    place: place.value,
    night_from: night_from.value,
    night_to: night_to.value,
    min_signal: min_signal.valueAsNumber,
    keep_days: keep_days.valueAsNumber,
    camera: camera.value,
  });
});
$("#network-internet").addEventListener("change", async (event) => {
  const error = $("#network-internet .error");
  error.textContent = "";
  try {
    await post("/api/camera-network/internet", { allowed: event.target.checked });
  } catch (problem) {
    error.textContent = problem.message;
  }
});
onSubmit($("#add-camera"), async ({ name, host, password }) => {
  await post("/api/cameras/add", { name: name.value, host: host.value, password: password.value });
  $("#add-camera").reset();
});
for (const item of document.querySelectorAll("[data-power]")) {
  item.addEventListener("click", () => {
    powerAction = item.dataset.power;
    $("#confirm span").textContent = {
      reboot: "Restart now? Recording stops for a few minutes.",
      poweroff: "Shut down now? Nothing is recorded until you turn it on again.",
      setup: "Restart and ask the setup questions again? Cameras and recordings are kept.",
    }[powerAction];
    $("#confirm").hidden = false;
  });
}
$("#alert").addEventListener("click", async () => {
  const paths = { wifi: "/api/nearby/seen", bluetooth: "/api/bluetooth/seen" };
  await Promise.all(Object.keys(status.alerts).map((kind) => post(paths[kind], {})));
  await refresh();
});
$("#confirm-no").addEventListener("click", () => { $("#confirm").hidden = true; });
$("#confirm-yes").addEventListener("click", async () => {
  $("#confirm").hidden = true;
  $("#power-error").textContent = "";
  try {
    await post("/api/power", { action: powerAction });
  } catch (problem) {
    $("#power-error").textContent = problem.message;
  }
});
// Wake at once instead of at the next refresh.
for (const kind of ["keydown", "mousemove", "mousedown", "touchstart"]) {
  $("#asleep").ownerDocument.addEventListener(kind, () => {
    if (!$("#asleep").hidden) setTimeout(() => refresh().catch(console.error), REFRESH_SECONDS * 1000);
    $("#asleep").hidden = true;
  });
}

open("cameras");
keepRefreshing();
