import { drawMap } from "./map.js";
import { drawProtection } from "./protection.js";
import { alertTitle, capital, clockTime, currentAlert, distanceMark, drawByCamera, drawWatch, image, make, newestAlert, readable, signalMark } from "./watch.js";
import { welcome } from "./welcome.js";
import { closeClip, closeLive, drawViews, playClip, showAges, showAlert, watchMotion } from "./views.js";

const REFRESH_SECONDS = 5;
// The Watch page asks for pictures and activity, which takes more work than the status.
const WATCH_SECONDS = 20;
const VEHICLES_SECONDS = 60;
const HEALTH_SECONDS = 20;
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
let tab = "watch";
let watched = { at: 0, data: null };
let vehiclesAt = 0;
const drawn = {};
let enrolling = null;
let bluetoothForms = null;
let incidents = null;
let cases = null;
let plates = null;
let sounds = null;
let drawHealth = null;
let healthAt = 0;
let powerAction = null;
let motionShown = null;

// Every page asks through this. When a change needs the PIN, it asks for that and tries again.
const plainFetch = window.fetch.bind(window);
window.fetch = async (path, options) => {
  const response = await plainFetch(path, options);
  if (response.status !== 423 || !(await askPin())) return response;
  return plainFetch(path, options);
};
let asking = null;

/** Show the box for the PIN. Several changes at once share one. True once it is right. */
function askPin() {
  asking ??= new Promise((resolve) => {
    const box = $("#pin");
    const form = box.querySelector("form");
    const error = form.querySelector(".error");
    form.reset();
    error.textContent = "";
    $("#pin-forgotten").textContent = "";
    form.onsubmit = async (event) => {
      event.preventDefault();
      try {
        await post("/api/lock/open", { pin: form.elements.pin.value });
        resolve(true);
        box.close();
      } catch (problem) {
        error.textContent = problem.message;
        form.reset();
      }
    };
    box.onclose = () => resolve(false); // no effect after the right PIN
    box.showModal();
  }).finally(() => { asking = null; });
  return asking;
}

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

function button(label, action, main = false) {
  const element = document.createElement("button");
  element.className = main ? "" : "quiet";
  element.textContent = label;
  element.addEventListener("click", action);
  return element;
}

/** A button that asks once more, because what it removes is gone at once. */
function removeButton(name, action) {
  const element = button("Remove", async () => {
    if (element.textContent === "Remove") {
      element.textContent = "Yes, remove";
      element.classList.add("sure");
      return;
    }
    element.disabled = true;
    try {
      await action();
      await refresh();
    } catch (problem) {
      element.textContent = "Remove";
      const line = element.closest("section")?.querySelector(".error");
      if (line) line.textContent = problem.message;
    }
    element.disabled = false;
  });
  element.setAttribute("aria-label", `Remove ${name}`);
  element.addEventListener("blur", () => {
    element.textContent = "Remove";
    element.classList.remove("sure");
  });
  return element;
}

/** Show one part of a page that has several. */
function showPart(page, part) {
  for (const section of page.querySelectorAll("[data-in]")) section.classList.toggle("off", section.dataset.in !== part);
  for (const item of page.querySelectorAll("[data-part]")) item.toggleAttribute("aria-current", item.dataset.part === part);
  page.scrollTop = 0;
  if (part === "bluetooth") bluetoothForms?.refresh();
}

/** Open the page's part with this element in it. */
function reveal(selector) {
  const element = $(selector);
  const page = element.closest("main");
  showPart(page, element.closest("[data-in]").dataset.in);
  return open(page.id);
}

/** Where a camera is added, with the first way open. */
async function addCamera() {
  const loaded = reveal("#add");
  $(status?.nas ? "#new-camera" : "#first-setup").open = true;
  $("#add").scrollIntoView({ block: "start" });
  await loaded;
  $("#add").scrollIntoView({ block: "start" }); // the list above has grown
}

/** Take over an address that was found, so that only a name is missing. */
async function useAddress(address) {
  await reveal("#add");
  $("#known-camera").open = true;
  const { host, name } = $("#add-camera").elements;
  host.value = address;
  $("#add-camera").scrollIntoView({ block: "center" });
  name.focus({ preventScroll: true });
}

/** "Front door" becomes front_door, the kind of name that every part of the system takes. */
function cameraId(text) {
  const id = text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if (!id) throw new Error("Enter a name with letters from a to z, such as Front door");
  return /^[a-z]/.test(id) ? id : `camera_${id}`;
}

const hourWords = (time) =>
  new Date(`2000-01-01T${time}`).toLocaleTimeString([], { hour: "numeric", ...(time.endsWith(":00") ? {} : { minute: "2-digit" }) });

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

/** Whether this part of the screen needs drawing again. Redrawing would close a clip that is playing. */
function changed(part, ...data) {
  const now = JSON.stringify(data);
  if (drawn[part] === now) return false;
  drawn[part] = now;
  return true;
}

const dayAndTime = (seconds) =>
  new Date(seconds * 1000).toLocaleString([], {
    weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });


function showHeader() {
  const { battery, silent } = status;
  $("#starting").hidden = true;
  $("#clock").textContent = clockTime(status.time);
  $("#battery").textContent = battery
    ? `${battery.percent}%${battery.charging ? ", plugged in" : ", on battery"}`
    : "";
  document.body.classList.toggle("silent", silent);
  $("#silent-band").hidden = !silent;
  if (!status.motion_live) $("#watch-live").hidden = true;
  $("#go-silent").hidden = silent || !status.bluetooth;
  const alert = silent ? null : newestAlert(status.alerts);
  $("#alert").hidden = !alert || tab === "watch";
  $("#asleep-alert").textContent = alert ? `${alertTitle(alert)}, ${clockTime(alert.start)}` : "";
  $("#asleep-silent").hidden = !silent;
}

async function setSilent(silent) {
  await post("/api/bluetooth/silent", { silent });
  await refresh();
}

async function markSeen() {
  const paths = { camera: "/api/watch/seen", wifi: "/api/nearby/seen", bluetooth: "/api/bluetooth/seen", incident: "/api/incidents/seen", protection: "/api/protection/seen", power: "/api/power/seen" };
  await Promise.all(Object.keys(status.alerts).map((kind) => post(paths[kind], {})));
  await refresh();
}

async function showIncidents(id) {
  if (!incidents) {
    const { mount } = await import("/incidents.js");
    incidents = mount($("#incidents"), { startCase: (values) => openCases((page) => page.start(values)), openCase: (id) => openCases((page) => page.show(id)) });
  }
  if (id) incidents.show(id);
  else await incidents.refresh();
}

async function openIncident(id) {
  await open("incidents");
  await showIncidents(id);
}

async function showCases() {
  if (!cases) {
    const { mount } = await import("/cases.js");
    cases = mount($("#cases"), { openIncident, openPlate });
  }
  await cases.refresh();
}

async function openCases(change) {
  await open("cases");
  await change(cases);
}

async function showSounds() {
  if (!sounds) {
    const { mount } = await import("/sounds.js");
    sounds = mount($("#sounds"), { get, post });
  }
  await sounds.refresh();
}

async function showHealth() {
  // It is only checked once a minute, and a week of readings is a lot to send.
  if (status.time - healthAt < HEALTH_SECONDS) return;
  drawHealth ??= (await import("/health.js")).drawHealth;
  const health = await get("/api/health");
  if (changed("health", health)) drawHealth($("#health"), health);
  healthAt = health.time ? status.time : 0;
}

async function loadWatch() {
  // A new alert should not wait for its picture.
  const alerts = JSON.stringify(status.alerts);
  if (watched.data && status.time - watched.at < WATCH_SECONDS && watched.alerts === alerts) return;
  const [seen, overview] = await Promise.all([get("/api/watch"), get("/api/overview")]);
  watched = { at: status.time, alerts, data: { ...seen, overview } };
}

/** The camera windows move between the Watch and Cameras pages. */
function showWall(before) {
  const wall = $("#wall");
  if (wall.nextElementSibling !== before) before.before(wall);
  const { cameras, activity } = watched.data;
  if (changed("wall", cameras)) {
    drawViews(wall, cameras, status.mode === "screen"
      ? "The other computer's cameras are on the Recordings page."
      : status.mode === "full" && status.frigate !== "running"
        ? "Frigate is not ready yet."
        : status.nas
          // Phones connect to the TrueNAS app's first page, which also passes the alerts on.
          ? welcome({ addCamera, connectPhone: () => window.open(`https://${location.hostname}:8792/`), testAlert: () => post("/api/alert-test", {}), nas: true })
          : welcome({ addCamera, connectPhone: () => reveal("#phones"), testAlert: () => reveal("#phones") }));
  }
  const { seen } = currentAlert(status, activity);
  showAlert(seen && cameras.some(({ name }) => name === seen.place) ? seen : null);
}

async function showWatch() {
  await loadWatch();
  showWall($("#history"));
  const minute = Math.floor(status.time / 60);
  const { mode, frigate, silent } = status;
  if (!changed("watch", watched.data, status.alerts, mode, frigate, silent, status.battery, status.disk_used_percent, minute)) return;
  drawWatch($("#now"), $("#history"), status, watched.data, { seen: markSeen, playClip, openIncident });
}

async function mountPlates() {
  const { mount } = await import("/plates.js");
  plates ??= mount($("#vehicles"), {
    openIncident,
    openCase: (id) => openCases((page) => page.show(id)),
    startCase: (values) => openCases((page) => page.start(values)),
  });
}

/** Only this project's own build of Frigate logs vehicles, so the page appears when it does.
 * A TrueNAS reads the plates in its clips instead. */
async function showVehicles() {
  let vehicles;
  if (status.reads_clips) $("[data-tab=vehicles]").hidden = false;
  if (status.mode === "full" && status.frigate === "running" && status.time - vehiclesAt >= VEHICLES_SECONDS) {
    vehiclesAt = status.time;
    const log = await get("/api/vehicles");
    vehicles = log.vehicles;
    // Saved plates can be looked at even without that build.
    if (log.available || (await get("/api/plates")).plates.length) $("[data-tab=vehicles]").hidden = false;
    if (!plates && log.available) await mountPlates();
  }
  if (tab === "vehicles") {
    if (!plates) await mountPlates();
    await plates.refresh(vehicles);
  } else if (plates && vehicles) plates.keep(vehicles);
}

async function openPlate(text) {
  await open("vehicles");
  await plates.show(text);
}

async function showViews() {
  await loadWatch();
  showWall($("#by-camera"));
  if (changed("views", watched.data, Math.floor(status.time / 60))) drawByCamera($("#by-camera"), status, watched.data);
}

function showRecordings() {
  const lite = status.mode === "lite";
  const ready = status.frigate === "running";
  $("#library").hidden = !lite;
  $("#frigate").hidden = lite || !ready;
  $("#frigate-wait").hidden = lite || ready;
  const waiting = {
    downloading: `Downloading Frigate. This happens once and can take a long time on a slow connection.${status.download_percent ? ` ${status.download_percent}% done.` : ""}`,
    starting: "Frigate is starting. This can take a few minutes on a small computer.",
    "not reachable": `Cannot reach Frigate at ${status.server}. Check that the other computer is on and on this network.`,
  };
  $("#frigate-wait p").textContent = waiting[status.frigate] ?? "";
  // Load the page only while someone can see it.
  const wanted = !lite && ready && tab === "recordings" && $("#asleep").hidden && !document.hidden;
  const frame = $("#frigate");
  if (wanted && !frame.src) frame.src = FRIGATE;
  if (!wanted && frame.src) frame.removeAttribute("src");
}

let clipCamera = ""; // empty for every camera

async function showLibrary() {
  const clips = await get("/api/clips");
  $("#no-clips").hidden = clips.length > 0;
  const names = [...new Set(clips.map(({ camera }) => camera))].sort();
  if (!names.includes(clipCamera)) clipCamera = "";
  if (!changed("clips", clips, clipCamera)) return;
  $("#clip-cameras").replaceChildren(...(names.length > 1 ? ["", ...names] : []).map((name) => {
    const input = make("input", { type: "radio", name: "clip-camera", checked: name === clipCamera });
    input.addEventListener("change", () => {
      clipCamera = name;
      showLibrary().catch(console.error);
    });
    return make("label", {}, input, make("span", { textContent: name ? capital(readable(name)) : "All cameras" }));
  }));
  const days = new Map();
  for (const clip of clips.filter(({ camera }) => !clipCamera || camera === clipCamera)) {
    const day = new Date(clip.start * 1000).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
    days.set(day, [...(days.get(day) ?? []), clip]);
  }
  $("#clips").replaceChildren(...[...days].flatMap(([day, found]) => [
    make("h2", { textContent: day }),
    make("div", { className: "clip-grid" }, ...found.map(clipCard)),
  ]));
}

function clipCard(clip) {
  const name = capital(readable(clip.camera));
  const card = make("button", { type: "button", className: "clip-card" },
    make("span", { className: "media" }, image(`/clips/${clip.camera}/${clip.file}.jpg`, "", "No picture")),
    make("span", { className: "about" }, make("b", { textContent: clockTime(clip.start) }), make("span", { textContent: name }),
      make("small", { textContent: `${clip.end - clip.start} s` })));
  card.setAttribute("aria-label", `Play ${name}, ${dayAndTime(clip.start)}`);
  card.addEventListener("click", () => {
    const player = $("#player");
    $("#playing").hidden = false;
    player.src = `/clips/${clip.camera}/${clip.file}.mp4`;
    player.play().catch(console.error);
    $("#now-playing").textContent = `${name}, ${dayAndTime(clip.start)}`;
    $("#library").scrollTop = 0;
  });
  return card;
}

function closePlayer() {
  $("#player").pause();
  $("#player").removeAttribute("src");
  $("#player").load();
  $("#playing").hidden = true;
}

function unknownVisit(visit) {
  const cell = document.createElement("span");
  cell.className = "unknown";
  cell.append(distanceMark(visit.distance, ` from ${visit.place}, ${visit.signals} signal${visit.signals === 1 ? "" : "s"}`));
  return cell;
}

function openEnroll(device) {
  enrolling = device.number;
  showPart($("#nearby"), "log");
  $("#enroll").hidden = false;
  $("#enroll").scrollIntoView({ block: "center" });
  $("#enroll").elements.name.focus();
}

async function showNearby() {
  const nearby = await get("/api/nearby");
  $("#wifi-state").textContent = {
    listening: "Listening. The adapter only receives, it never connects to anything.",
    "no adapter": "No listening adapter found. Plug in the USB Wi-Fi adapter.",
    off: "Turned off.",
    starting: "Starting.",
  }[nearby.state];
  if (changed("enrolled", nearby.enrolled)) {
    $("#enrolled").replaceChildren(...nearby.enrolled.map((name) =>
      make("li", {}, name, removeButton(name, () => post("/api/nearby/forget", { name })))));
    if (!nearby.enrolled.length) {
      $("#enrolled").textContent = "Nobody yet. Connect the phone to your Wi-Fi near this computer, then choose it on the map and press Enroll.";
    }
  }
  fillTable("#visits", nearby.visits.map((visit) => [
    `${dayAndTime(visit.start)} to ${clockTime(visit.end)}`,
    unknownVisit(visit),
    [
      visit.closer ? "came closer" : "",
      visit.unusual ? "unusual at that hour" : "",
      visit.end - visit.start < 60 && visit.distance !== "near" ? "passed by" : "",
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
  const protection = await get("/api/protection");
  const editing = $("#protection").contains(document.activeElement) && document.activeElement.matches("input");
  if (!editing && changed("protection", protection)) {
    drawProtection($("#protection"), protection, async (action, body) => {
      await post(`/api/protection/${action}`, body);
      document.activeElement.blur();
      await refresh();
    });
  }
  if (status.bluetooth && !bluetoothForms) {
    $("#bluetooth").hidden = false;
    $("[data-part=bluetooth]").hidden = false;
    const { mount } = await import("/bluetooth.js");
    bluetoothForms = mount($("#bluetooth"));
  }
  drawMap($("#map"), await get("/api/nearby/map"), { enroll: openEnroll, name: (device) => {
      showPart($("#nearby"), "bluetooth");
      bluetoothForms.name(device);
    } });
}

async function showSystem() {
  $("#alerts-page").href = `https://${location.hostname}:8792/`;
  facts("#facts", {
    Mode: MODES[status.mode],
    Frigate: status.mode === "lite" ? null : status.frigate,
    "Network address": status.address ?? "Not connected",
    Storage: status.disk_missing ? "The drive for the recordings is missing" : `${status.disk_free_gb} GB free, ${status.disk_used_percent}% used`,
  });
  showAlertHours();
  if (status.windows) await showAi();
  if (status.windows) showStandby(await get("/api/standby"));
  $("#phone-address").textContent = `https://${status.address ?? "secure-home.local"}:8971`;
  $("#motion-live").hidden = status.motion_live_enabled === undefined;
  $("#motion-live input").checked = Boolean(status.motion_live_enabled);
  const network = await get("/api/camera-network");
  $("#camera-network").hidden = network.kind === "none" && !network.off;
  showSwitch(network);
  if (network.kind !== "none") showNetwork(network);
  const laptop = !status.windows && !status.nas;
  const router = !laptop ? { state: "off" } : await get("/api/router-wifi");
  if (laptop) showRouter(router, network);
  showPhones(await get("/api/phones"), network, router);
  showCopies(await get("/api/copies"));
  if (status.mode === "lite") showReader(await get("/api/reader"));
  if (laptop) {
    showAway(await get("/api/away"));
    showLock(await get("/api/lock"));
    showNasCameras(await get("/api/nas-cameras"));
    showUpdate(await get("/api/update"));
  }
  const cameras = Object.entries(await get("/api/cameras"));
  showTapo(cameras, await get("/api/cameras/quality"));
  $("#own-address").textContent = status.address ?? "secure-home.local";
  $("#streams").replaceChildren(...cameras.map(([name]) => {
    const item = document.createElement("li");
    item.textContent = `http://${status.address ?? "secure-home.local"}:8710/${name}.ts`;
    return item;
  }));
}

function showAlertHours() {
  const { alert_hours: hours, night } = status;
  // Only when something changed, so that this doesn't undo what somebody is typing
  if (!hours || !changed("alert-hours", hours, night)) return;
  const form = $("#alert-hours form");
  form.when.options[0].textContent = `At night, ${hourWords(night.from)} to ${hourWords(night.to)}`;
  for (const name of ["when", "from", "to"]) form.elements[name].value = hours[name];
  chooseAlertHours();
}

/** The two times are only needed, and only checked, for hours of one's own. */
function chooseAlertHours() {
  const form = $("#alert-hours form");
  const own = form.when.value === "hours";
  form.querySelector("div").hidden = !own;
  for (const name of ["from", "to"]) form.elements[name].disabled = !own;
}

const QUALITIES = {
  full: "Best quality",
  auto: "Lower on low battery",
  low: "Always lower",
};

function showTapo(cameras, { cameras: quality, light_video: light }) {
  $("#quality-hint").hidden = !cameras.length;
  $("#light-video").hidden = light === null;
  const box = $("#light-video input");
  if (!box.disabled) box.checked = Boolean(light);
  // Drawing the table again would close a list that is open.
  if ($("#tapo").contains(document.activeElement) && document.activeElement.matches("select")) return;
  if (!changed("tapo", cameras, quality)) return;
  $("#tapo").replaceChildren(...(cameras.length ? cameras.map(([name, host]) => {
    const { battery, failures, online } = quality[name] ?? {};
    const bad = failures || online === false;
    const state = online === false ? "Offline" : failures ? "Not reached" : battery == null ? "Not checked yet" : `Connected, battery ${battery}%`;
    return make("div", { className: "camera-row" },
      make("div", { className: "who" },
        make("b", { textContent: capital(readable(name)) }),
        make("span", { className: `state ${bad ? "bad" : battery == null ? "" : "good"}`, textContent: state }),
        make("small", { textContent: host })),
      qualityChoice(name, quality[name] ?? { quality: "full" }),
      removeButton(readable(name), () => post("/api/cameras/remove", { name })),
      bad ? make("p", { className: "hint", textContent: online === false ? "Secure-Home keeps trying, and goes on by itself when the camera is back. Check that it is charged and near the router or Wi-Fi extender." : "Walk past it to wake it, and check its password. If it was set up with the Tapo app, Third-Party Compatibility has to be on there. To try again right away, press Remove and add the camera again. Its clips stay." }) : null);
  }) : [make("p", { className: "hint", textContent: "None yet. Add the first one below." })]));
}

/** The list to choose a camera's quality from, and what its last recording was like. */
function qualityChoice(name, { quality, recording }) {
  const select = document.createElement("select");
  select.setAttribute("aria-label", `Recording quality of ${readable(name)}`);
  select.append(...Object.entries(QUALITIES).map(([value, label]) => new Option(label, value)));
  select.value = quality;
  select.addEventListener("change", async () => {
    const error = $("#quality-error");
    error.textContent = "";
    select.disabled = true;
    try {
      await post("/api/cameras/quality", { name, quality: select.value });
    } catch (problem) {
      select.value = quality;
      error.textContent = problem.message;
    }
    select.disabled = false;
    select.blur();
    await refresh();
  });
  const cell = document.createElement("div");
  cell.append(select);
  if (quality !== "full") {
    const warning = document.createElement("p");
    warning.className = "hint";
    warning.textContent = "Plates may not be readable";
    cell.append(warning);
  }
  if (recording) {
    const last = document.createElement("p");
    last.className = "hint";
    last.textContent = `Last recording: ${recording.width} x ${recording.height}, ${recording.mb_per_minute} MB a minute`;
    cell.append(last);
  }
  return cell;
}

/** The switches that only the Windows app has. */
async function showAi() {
  let parts;
  try {
    parts = await get("/api/ai");
  } catch {
    return; // Frigate has no settings yet
  }
  for (const box of document.querySelectorAll("#ai input")) {
    if (!box.disabled) box.checked = parts[box.name];
  }
}

async function findCameras() {
  const search = $("#find-cameras");
  search.disabled = true;
  search.textContent = "Searching";
  $("#find-error").textContent = "";
  try {
    const response = await fetch("/api/find-cameras");
    const found = await response.json();
    if (!response.ok) throw new Error(found.error);
    const used = Object.values(await get("/api/cameras"));
    fillTable("#found-cameras", found.map(({ address, model }) => [
      model ?? "Tapo camera",
      address,
      used.includes(address) ? "Already added" : button("Use this address", () => useAddress(address)),
    ]), "No Tapo camera answered. Check that it is on the same network as this computer, or type its address below.");
  } catch (problem) {
    $("#find-error").textContent = problem.message;
  }
  search.disabled = false;
  search.textContent = "Find cameras";
}

const FIRST_STEPS = {
  searching: "Looking for Wi-Fi networks. This takes about 20 seconds.",
  asking: "Joining the camera's own Wi-Fi. This takes up to 2 minutes.",
  sending: "Giving the camera your Wi-Fi. This takes up to 2 minutes.",
  waiting: "Waiting for the camera on your Wi-Fi. This takes up to 2 minutes.",
  claiming: "Giving the camera its password.",
};
let firstTimer = null;

/** Setting up a camera without the Tapo app. Asks again by itself while it is busy. */
async function showFirstSetup() {
  clearTimeout(firstTimer);
  const { step, missing, asked, found = [], new: isNew = [], searched, camera, report, can, problem, router_refused: refused, done, unfinished, targets, password_saved: saved } = await get("/api/first-setup");
  const busy = step !== "idle";
  if (busy) firstTimer = setTimeout(() => showFirstSetup().catch(console.error), 2000);
  $("#first-look").disabled = busy;
  $("#first-missing").textContent = missing ? `${missing}. Then open this again.` : "";
  $("#first-state").textContent = busy ? FIRST_STEPS[step]
    : done ? `${done.name} is set up at ${done.address}. The list above shows when it is connected.${done.motion ? "" : " It did not turn on motion detection."}`
      : searched && !found.some(({ likely }) => likely) ? "No network has the usual name of a new camera. Its light has to blink red and green. If it does, its network may have another name: turn the camera off, search, turn it on and search again. The new one is marked." : "";
  $("#first-problem").textContent = !busy && problem ? `${problem}.${status?.windows ? "" : " If it doesn't work, use the steps with the Tapo app below."}` : "";
  $("#first-finish").hidden = busy || !unfinished;
  $("#first-refused").hidden = busy || !refused;
  fillTable("#first-found", busy ? [] : found.map(({ name, signal, bssid, open, near, likely }) => [
    name || "Hidden network",
    likely ? "Probably a new camera" : isNew.includes(bssid) ? "Not there last time" : "",
    signalMark(signal),
    !open ? "Needs a password"
      : !name ? ""
        : !near ? "Too far away"
          : button(likely ? "Ask this camera" : "This is my camera", () => firstStep("/api/first-setup/look", { bssid, mine: true }), likely),
  ]), "");
  facts("#first-report", busy || !report ? {} : {
    Camera: camera,
    Model: report.model ?? "Not told",
    Firmware: report.firmware,
    "Setup without the app": can ? "Looks possible" : "Not possible with this camera. Use the steps with the Tapo app",
    "Sees your Wi-Fi": Object.entries(report.sees).map(([name, seen]) => `${name}: ${seen ? "yes" : "no"}`).join(", "),
  });
  const form = $("#first-form");
  form.hidden = busy || !can;
  if (changed("first-targets", targets)) {
    form.elements.target.replaceChildren(...targets.map(({ kind, name }) =>
      new Option({ router: `${name} (your router, may not work if hidden)`, other: "Your router (type its Wi-Fi name)" }[kind] ?? `${name} (this laptop)`, kind)));
  }
  const own = targets.find((target) => target.own)?.own;
  if (own && !form.elements.ssid.value) form.elements.ssid.value = own;
  showTarget();
  form.dataset.camera = asked ?? "";
  $("#first-router-hint").hidden = Boolean(status?.windows) || targets.some(({ kind }) => kind !== "cameras");
  form.elements.password.required = !saved;
  for (const part of ["#first-password", "#first-password-hint"]) $(part).hidden = saved;
}

function showTarget() {
  const { target, ssid, wifi_password: password } = $("#first-form").elements;
  const other = target.value === "other";
  $("#first-other").hidden = !other;
  ssid.required = password.required = other;
}

async function firstStep(path, body) {
  $("#first-problem").textContent = "";
  try {
    await post(path, body);
    await showFirstSetup();
  } catch (problem) {
    $("#first-problem").textContent = problem.message;
  }
}

function showUpdate({ step, installed, last, problem, version, percent, doing }) {
  $("#update-version").textContent = installed ? `This computer has version ${installed}.` : "";
  $("#update-last").hidden = !last.state;
  $("#update-last").textContent = {
    trial: `Version ${last.version} is being checked. Leave the computer on for a few more minutes.`,
    failed: `Version ${last.version} did not work, because ${last.reason}. The computer went back to the version before it, and nothing was lost.`,
    done: `Updated on ${dayAndTime(last.time)}.`,
  }[last.state] ?? "";
  $("#update-start").hidden = step !== "idle" || last.state === "trial";
  $("#update-found").hidden = step !== "found";
  $("#update-new").textContent = `Version ${version}`;
  $("#update-busy").hidden = !["looking", "installing", "restarting"].includes(step);
  $("#update-doing").textContent = {
    looking: "Looking at the USB stick...",
    installing: `${doing || "Starting"}...`,
    restarting: "The new version is ready. Restarting...",
  }[step] ?? "";
  const bar = $("#update-busy progress");
  bar.hidden = step !== "installing";
  bar.value = percent ?? 0;
  if (problem || step !== "idle") $("#updates .error").textContent = problem ?? "";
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

function showPhones({ phones, code, minutes_left: minutes, away }, network, router) {
  $("#phone-away").textContent = away
    ? "Away from home, it works through Tailscale. The app learns how by itself while it is connected here, and Tailscale has to be on at the phone."
    : "It works on the same network as this PC. To use it away from home too, install Tailscale on this PC and on the phone, and sign in to the same account on both.";
  // Drawing it again would take back a Remove that asks once more.
  if (changed("phones", phones)) {
    fillTable("#phone-list", phones.map(({ id, name, added, here }) => [
      name, here === "now" ? "Gets alerts now" : here ? `Last here ${dayAndTime(here)}` : `Not here now. Connected ${dayAndTime(added)}`,
      removeButton(name, () => post("/api/phones/remove", { id })),
    ]), "No phones yet.");
  }
  $("#phone-waiting").hidden = !code;
  $("#phone-code").textContent = code ? "Make a new code" : "Connect a phone";
  if (!code) return;
  const ways = [];
  if (network.name) ways.push([`the Wi-Fi "${network.name}"`, network.address]);
  if (router.address) ways.push([`your router's Wi-Fi "${router.name}"`, router.address]);
  if (!ways.length) {
    ways.push(["the same network as this computer", network.kind === "none" ? status.address ?? "Not connected" : network.address]);
  }
  $("#phone-wifi").textContent = ways.map(([wifi]) => wifi).join(" or ");
  $("#laptop-address").textContent = ways.length === 1
    ? ways[0][1]
    : ways.map(([wifi, address]) => `${address} on ${wifi}`).join(", or ");
  $("#one-time-code").textContent = code;
  $("#code-minutes").textContent = minutes > 1 ? `${minutes} more minutes` : "less than 2 more minutes";
}

function showAway({ state, new: isNew, url, picture, address, name, online, days_left: days }) {
  $("#away").hidden = state === "missing";
  $("#away-state").textContent = {
    off: "Off. The phone app gets alerts and video only while the phone is on the same network as this computer.",
    starting: "Starting.",
    sign_in: url ? (isNew ? "Almost done. Three steps on your phone:" : "Signed out. Sign in again:") : "Asking Tailscale for a code. This needs internet.",
    approve: "Signed in. Tailscale waits until you approve this computer on its website.",
    on: online ? "On. The phone app works anywhere." : "On, but there is no internet now, so it works only here.",
  }[state] ?? "";
  $("#away-sign-in").hidden = state !== "sign_in" || !url;
  const image = $("#away-sign-in img");
  image.hidden = !picture;
  if (picture && image.src !== picture) image.src = picture;
  $("#away-link").textContent = url ?? "";
  facts("#away-facts", state === "on" ? { "Address there": address, Name: name } : {});
  $("#away-expiry").hidden = state !== "on" || days === null;
  $("#away-expiry").textContent = `Tailscale signs this computer out in ${days} days. To prevent that, open the list of machines on Tailscale's website and turn off key expiry for this one.`;
  $("#away-start").hidden = state !== "off";
  $("#away-stop").hidden = state === "off";
}

function showLock({ set, closed, removed_at: removedAt }) {
  $("#lock-state").textContent = !set
    ? "Off. Anyone at this screen can change everything."
    : removedAt
      ? `On. It will be removed on ${dayAndTime(removedAt)}, because somebody said it was forgotten. Entering the PIN stops that.`
      : closed ? "On." : "On, and open now. It locks by itself 10 minutes after the last change.";
  $("#lock-open").hidden = !closed;
  $("#lock-now").hidden = !set || closed;
  $("#lock-remove").hidden = !set;
}

function showCopies({ reports, host, problem, waiting, copied_at: copiedAt, missed, refused, there }) {
  $("#copies-on").hidden = !host;
  $("#copies-connect").hidden = Boolean(host);
  if (!host) return;
  const state = $("#copies-state");
  state.className = problem ? "error" : "";
  state.textContent = problem ? `${problem}.` : waiting ? "Copying." : waiting === 0 ? "Everything has been copied." : "Starting.";
  const gigabytes = (bytes) => (bytes / 1e9).toFixed(1);
  facts("#copies-facts", {
    TrueNAS: host,
    "Waiting to be copied": waiting ? String(waiting) : null,
    "Last copied": copiedAt ? dayAndTime(copiedAt) : null,
    "Clips there": there ? `${there.clips}, ${gigabytes(there.bytes)} of ${gigabytes(there.limit)} GB` : null,
    "Incident reports there": reports === false ? "None. The app on the TrueNAS is too old for them. Install the newer one there" : there ? String(there.reports) : null,
    "Deleted here before they were copied": missed ? String(missed) : null,
    "Refused or unreadable": refused ? String(refused) : null,
  });
}

function showNasCameras({ host, done, problem }) {
  $("#nas-cameras-on").hidden = !host;
  $("#nas-cameras-connect").hidden = Boolean(host);
  if (!host) return;
  const where = `The TrueNAS at ${host}`;
  $("#nas-cameras-state").textContent = done
    ? `${where} runs the cameras. This laptop can be off.${problem ? ` But: ${problem}.` : ""}`
    : `${where} takes over the cameras in a few minutes. Until then, this laptop runs them, so leave it on.${problem ? ` ${problem}.` : ""}`;
}

function showStandby({ host, holds, problem }) {
  $("#standby-on").hidden = !host;
  $("#standby-connect").hidden = Boolean(host);
  if (!host) return;
  const text = $("#standby-state");
  text.className = problem ? "error" : "";
  const now = holds ? "This PC runs the cameras." : "The TrueNAS runs the cameras, until this PC takes them back.";
  text.textContent = problem ? `${now} ${problem}.` : `${now} The TrueNAS at ${host} takes over about a minute after the PC goes offline.`;
}

const READER = {
  running: "On.",
  starting: "Starting. This takes a minute.",
  "not reachable": "No answer from the TrueNAS. Clips are still recorded, but plates and faces are not read until it is back.",
  "needs sign-in": "The TrueNAS asks for a sign-in. Stop, then connect again.",
  "sign-in refused": "The TrueNAS no longer accepts that user name and password. Stop, then connect again.",
};

function showReader({ server, state, cameras }) {
  $("#reader-on").hidden = !server;
  $("#reader-connect").hidden = Boolean(server);
  if (!server) return;
  const text = $("#reader-state");
  text.className = ["running", "starting"].includes(state) ? "" : "error";
  text.textContent = READER[state] ?? READER.starting;
  facts("#reader-facts", {
    TrueNAS: server,
    "This computer's address": status.address,
    "Has seen something at": cameras.join(", ") || "No camera yet",
  });
}

/** Off is for a farm where every camera uses the router. */
function showSwitch({ kind, off, used_by: usedBy = [] }) {
  const on = kind !== "none";
  $("#network-on").hidden = !on;
  // Without this, it is off because the router needs the only Wi-Fi card.
  $("#network-switch").hidden = !on && !off?.by_owner;
  $("#network-switch button").textContent = on ? "Turn off" : "Turn on";
  $("#network-switch").dataset.on = on;
  $("#network-need").hidden = !on;
  $("#network-agree").hidden = !usedBy.length;
  $("#network-switch").elements.agree.required = usedBy.length > 0;
  $("#network-used").textContent = `Turn it off anyway: ${usedBy.map((name) => name.replaceAll("_", " ")).join(", ")} ${usedBy.length === 1 ? "uses it and stops recording until it is" : "use it and stop recording until they are"} on the router`;
  if (on) return;
  $("#new-camera-wifi").textContent = "";
  if (off) $("#network-state").textContent = off.by_owner ? `Off. ${off.name || "It"} can be turned on again with the same password.` : "Off, because this laptop's Wi-Fi card is used for your router. It comes back when you disconnect there.";
}

function showNetwork(network) {
  $("#network-state").textContent = network.state === "active"
    ? (network.kind === "wifi" ? "On, using the built-in Wi-Fi (2.4 GHz)." : "On, through the network port.")
    : "Not running. Trying again every few seconds.";
  facts("#network-facts", { Name: network.name, Password: network.password ?? (network.name && "Hidden. Unlock it under PIN for changes") });
  $("#new-camera-wifi").textContent = network.kind === "wifi" && network.name
    ? ` For this computer's own, choose ${network.name}. Its password is under Wi-Fi at the top of this page.`
    : "";
  fillTable("#joined", network.connected.map((device) => [
    device.name || "Unnamed device",
    device.address,
    button("Use this address", () => useAddress(device.address)),
  ]), "Nothing has joined yet.");
  $("#network-internet").elements.allowed.checked = network.internet;
}

function showRouter({ state, name, how, address, signal, problem, replaces }, network) {
  const on = state !== "off";
  $("#router-on").hidden = !on;
  $("#router-connect").hidden = on;
  $("#router-problem").textContent = !on && problem ? `${problem}.` : "";
  $("#router-replace").hidden = !replaces;
  $("#router-replaces").textContent = replaces ?? "";
  $("#router-connect").elements.replace.required = Boolean(replaces);
  $("#router-shared").hidden = how !== "shared";
  if (!on) return;
  const line = $("#router-state");
  line.className = problem ? "error" : "";
  line.textContent = problem ? `Not connected. ${problem}. Trying again every minute.`
    : state === "connected" ? "Connected."
    : "Connecting. This can take a minute or two.";
  facts("#router-facts", {
    Name: name,
    "This laptop's address": address,
    Signal: signal && (signal >= -60 ? "Strong" : signal >= -72 ? "Medium" : "Weak"),
    "Camera Wi-Fi": how === "alone" && network.kind !== "wifi" ? "Off. Connect the cameras to the router" : null,
  });
}

function pauseVideos() {
  for (const video of document.querySelectorAll("video")) video.pause();
}

function sleepOrWake() {
  const asleep = status.idle_seconds >= SLEEP_AFTER_SECONDS;
  if (asleep) {
    $("#asleep time").textContent = clockTime(status.time);
    pauseVideos();
    closeLive();
    closeClip();
  }
  $("#asleep").hidden = !asleep;
}

async function refresh() {
  status = await get("/api/status");
  // linux is the laptop. In the Windows app and on a TrueNAS, that system looks after the
  // Wi-Fi, the power and the sign-in, so those parts are left out.
  const place = status.nas ? "nas" : status.windows ? "windows" : "linux";
  for (const element of document.querySelectorAll("[data-mode], [data-on]")) {
    const { mode = status.mode, on = place } = element.dataset;
    element.hidden = !mode.split(" ").includes(status.mode) || !on.split(" ").includes(place);
  }
  sleepOrWake();
  showHeader();
  $("#paused-band").hidden = !status.paused;
  $("#paused-band").textContent = status.nas
    ? "The Windows PC runs the cameras now. This TrueNAS takes over by itself when the PC goes offline. Until then, you find new recordings on the PC, and here what the TrueNAS recorded itself."
    : "The TrueNAS still runs the cameras. This PC takes them back in a moment.";
  showRecordings();
  if (!$("#asleep").hidden) return;
  if (tab === "watch") await showWatch();
  if (tab === "views") await showViews();
  await showVehicles();
  if (tab === "recordings" && status.mode === "lite") await showLibrary();
  if (tab === "incidents") await showIncidents();
  if (tab === "cases") await showCases();
  if (tab === "nearby") await showNearby();
  if (tab === "sounds") await showSounds();
  if (tab === "health") await showHealth();
  if (tab === "system") await showSystem();
}

async function open(name) {
  if (name !== tab) {
    closePlayer();
    pauseVideos();
    closeLive();
    closeClip();
  }
  tab = name;
  for (const main of document.querySelectorAll("main")) main.classList.toggle("open", main.id === name);
  for (const item of document.querySelectorAll("nav button")) {
    item.toggleAttribute("aria-current", item.dataset.tab === name);
  }
  if (status) await refresh();
}

/** Open the camera that movement has just woken. Someone who is typing keeps their page. */
async function showMotion() {
  const { motion_live: motion } = status;
  // With a TV connected, that is where it opens.
  if (!motion || motion.id === motionShown || status.tv) return;
  const busy = document.activeElement?.matches("input, textarea, select") || document.querySelector("video:not([hidden])[src]");
  $("#watch-live").hidden = !busy;
  if (busy) return;
  await watchLive(false);
}

async function watchLive(chosen) {
  const { motion_live: motion } = status;
  $("#watch-live").hidden = true;
  if (!motion || motion.id === motionShown) return;
  motionShown = motion.id;
  document.activeElement?.blur();
  if (!["watch", "views"].includes(tab)) await open("watch");
  watchMotion(motion, chosen);
}

async function keepRefreshing() {
  try {
    await refresh();
    await showMotion();
  } catch (problem) {
    console.error(problem); // the control center is restarting
  }
  setTimeout(keepRefreshing, REFRESH_SECONDS * 1000);
}

/** Hear about movement at once. The server holds each request until there is some. */
async function waitForMotion() {
  let newest = 0;
  while (true) {
    try {
      const response = await fetch(`/api/motion-live?after=${newest}`);
      if (response.status === 404) return; // this server only offers it in the status
      if (!response.ok) throw new Error(`Waiting for movement: ${response.status}`);
      const { motion_live: motion } = await response.json();
      if (motion) {
        newest = motion.id;
        await refresh();
        await showMotion();
      }
    } catch (problem) {
      console.error(problem); // the control center is restarting
      await new Promise((resolve) => { setTimeout(resolve, REFRESH_SECONDS * 1000); });
    }
  }
}

for (const item of document.querySelectorAll("nav button")) {
  item.addEventListener("click", () => open(item.dataset.tab));
}
for (const [page, first] of [["#system", "cameras"], ["#nearby", "map"]]) {
  showPart($(page), first);
  for (const item of document.querySelectorAll(`${page} [data-part]`)) {
    item.addEventListener("click", () => showPart($(page), item.dataset.part));
  }
}
for (const item of document.querySelectorAll("[data-add-camera]")) {
  item.addEventListener("click", () => addCamera().catch(console.error));
}
$("#close-player").addEventListener("click", closePlayer);
onSubmit($("#enroll"), async ({ name, agreed }) => {
  await post("/api/nearby/enroll", { id: enrolling, name: name.value, agreed: agreed.checked });
  $("#enroll").reset();
  $("#enroll").hidden = true;
});
$("#enroll-cancel").addEventListener("click", () => { $("#enroll").hidden = true; });
onSubmit($("#alert-hours form"), async ({ when, from, to }) => {
  await post("/api/alert-hours", { when: when.value, from: from.value, to: to.value });
});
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
onSubmit($("#network-switch"), async ({ agree }) => {
  await post("/api/camera-network/switch", { enabled: $("#network-switch").dataset.on !== "true", agree: agree.checked });
  agree.checked = false;
  await refresh();
});
onSubmit($("#add-camera"), async ({ name, host, password }) => {
  await post("/api/cameras/add", { name: cameraId(name.value), host: host.value, password: password.value });
  $("#add-camera").reset();
});
onSubmit($("#reader-connect"), async ({ host, user, password }) => {
  await post("/api/reader/connect", { host: host.value, user: user.value, password: password.value });
  $("#reader-connect").reset();
});
$("#reader-stop").addEventListener("click", async () => {
  const error = $("#reader-on .error:last-child");
  error.textContent = "";
  try {
    await post("/api/reader/disconnect", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
});

onSubmit($("#nas-cameras-connect"), async ({ host, code }) => {
  await post("/api/nas-cameras/connect", { host: host.value, code: code.value });
  $("#nas-cameras-connect").reset();
});
onSubmit($("#standby-connect"), async ({ host, code }) => {
  await post("/api/standby/connect", { host: host.value, code: code.value });
  $("#standby-connect").reset();
});
$("#standby-stop").addEventListener("click", async () => {
  const error = $("#standby-on .error:last-child");
  error.textContent = "";
  try {
    await post("/api/standby/disconnect", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
});
$("#nas-cameras-stop").addEventListener("click", async () => {
  const error = $("#nas-cameras-on .error:last-child");
  error.textContent = "";
  try {
    await post("/api/nas-cameras/disconnect", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
});
onSubmit($("#copies-connect"), async ({ host, code }) => {
  await post("/api/copies/connect", { host: host.value, code: code.value });
  $("#copies-connect").reset();
});
onSubmit($("#router-connect"), async ({ name, password, replace }) => {
  await post("/api/router-wifi/connect", { name: name.value, password: password.value, replace: replace.checked });
  $("#router-connect").reset();
});
$("#router-stop").addEventListener("click", async () => {
  const error = $("#router-on .error:last-child");
  error.textContent = "";
  try {
    await post("/api/router-wifi/disconnect", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
});
$("#copies-stop").addEventListener("click", async () => {
  const error = $("#copies-on .error:last-child");
  error.textContent = "";
  try {
    await post("/api/copies/disconnect", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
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
$("#test-alert button").addEventListener("click", async () => {
  const [told, error] = [$("#test-alert .hint"), $("#test-alert .error")];
  told.textContent = error.textContent = "";
  try {
    await post("/api/alert-test", {});
    told.textContent = "Sent. It should arrive within a few seconds.";
  } catch (problem) {
    error.textContent = problem.message;
  }
});
$("#alert-test").addEventListener("click", async () => {
  const error = $("#phones .error");
  const told = $("#alert-tested");
  error.textContent = "";
  told.hidden = true;
  try {
    await post("/api/alert-test", {});
    const { phones } = await get("/api/phones");
    const here = phones.filter((phone) => phone.here === "now").map((phone) => phone.name);
    told.textContent = here.length
      ? `Sent. You should hear it here and on ${here.join(", ")} within a few seconds.`
      : "Sent to this screen only, because no phone is listening now.";
    told.hidden = false;
  } catch (problem) {
    error.textContent = problem.message;
  }
});
for (const step of ["start", "stop"]) {
  $(`#away-${step}`).addEventListener("click", async () => {
    const error = $("#away .error");
    error.textContent = "";
    try {
      await post(`/api/away/${step}`, {});
      await refresh();
    } catch (problem) {
      error.textContent = problem.message;
    }
  });
}
onSubmit($("#lock form"), async ({ pin }) => {
  await post("/api/lock/set", { pin: pin.value });
  $("#lock form").reset();
});
$("#lock-open").addEventListener("click", async () => {
  if (await askPin()) await refresh();
});
$("#lock-now").addEventListener("click", async () => {
  await post("/api/lock/close", {});
  await refresh();
});
$("#lock-remove").addEventListener("click", async () => {
  try {
    await post("/api/lock/set", { pin: "" });
    await refresh();
  } catch (problem) {
    $("#lock .error").textContent = problem.message;
  }
});
$("#pin-cancel").addEventListener("click", () => $("#pin").close());
$("#pin-forgot").addEventListener("click", async () => {
  await post("/api/lock/forgot", {});
  $("#pin-forgotten").textContent = "It will be removed in 24 hours. The phones have been told.";
});
$("#watch-live").addEventListener("click", () => watchLive(true).catch(console.error));
$("#phone-code").addEventListener("click", async () => {
  const error = $("#phones .error");
  error.textContent = "";
  try {
    await post("/api/phones/code", {});
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
  }
});
for (const step of ["look", "install"]) {
  $(`#update-${step}`).addEventListener("click", async () => {
    const error = $("#updates .error");
    error.textContent = "";
    try {
      await post(`/api/update/${step}`, {});
      await refresh();
    } catch (problem) {
      error.textContent = problem.message;
    }
  });
}
$("#alert-hours select").addEventListener("change", chooseAlertHours);
$("#motion-live input").addEventListener("change", async (event) => {
  const error = $("#motion-live .error");
  error.textContent = "";
  try {
    await post("/api/motion-live", { enabled: event.target.checked });
  } catch (problem) {
    error.textContent = problem.message;
  }
});
$("#light-video input").addEventListener("change", async ({ target: box }) => {
  const error = $("#light-video .error");
  error.textContent = "";
  box.disabled = true;
  try {
    await post("/api/cameras/light-video", { enabled: box.checked });
  } catch (problem) {
    box.checked = !box.checked;
    error.textContent = problem.message;
  }
  box.disabled = false;
});
for (const box of document.querySelectorAll("#ai input")) {
  box.addEventListener("change", async () => {
    const error = $("#ai .error");
    error.textContent = "";
    box.disabled = true;
    try {
      await post("/api/ai", { part: box.name, enabled: box.checked });
    } catch (problem) {
      box.checked = !box.checked;
      error.textContent = problem.message;
    }
    box.disabled = false;
  });
}
$("#find-cameras").addEventListener("click", findCameras);
$("#first-form").elements.target.addEventListener("change", showTarget);
$("#first-look").addEventListener("click", () => firstStep("/api/first-setup/look", {}));
$("#first-finish").addEventListener("click", () => firstStep("/api/first-setup/finish", {}));
$("#first-setup").addEventListener("toggle", () => {
  if ($("#first-setup").open) showFirstSetup().catch(console.error);
});
onSubmit($("#first-form"), async ({ name, target, password, ssid, wifi_password: wifiPassword }) => {
  await post("/api/first-setup/start", {
    camera: $("#first-form").dataset.camera, name: cameraId(name.value), target: target.value, password: password.value, ssid: ssid.value, wifi_password: wifiPassword.value,
  });
  password.value = "";
  await showFirstSetup();
});
$("#app-settings").addEventListener("click", () => window.secureHome?.openSettings());
$("#alert").addEventListener("click", () => open("watch"));
$("#go-silent").addEventListener("click", () => setSilent(true).catch(console.error));
$("#end-silent").addEventListener("click", () => setSilent(false).catch(console.error));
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

window.secureHome?.onOpen((page) => open(page).catch(console.error));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    pauseVideos();
    closeLive();
  }
  if (status) refresh().catch(console.error);
});

open("watch");
keepRefreshing();
waitForMotion();
