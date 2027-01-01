// The TrueNAS page of Secure Home. The laptop's own page is in usb-os/secure_home/web.

const $ = (selector) => document.querySelector(selector);
const FRESH_SECONDS = 120; // older alerts are shown, but make no sound
const FROZEN_SECONDS = 6;
const SEEN = "seen-alert";

/** What this page gets the alerts and pictures from. */
const source = () => (state?.here ? "camera program" : state?.pc ? "Windows PC" : "laptop");
let state = null;
let events = null;
let live = null;
let sounded = null; // the last alert this page knows about
let audio = null;

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
}

const readable = (name) => {
  const text = name.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};
const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function when(seconds) {
  const date = new Date(seconds * 1000);
  if (date.toDateString() === new Date().toDateString()) return clock(seconds);
  return `${date.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })}, ${clock(seconds)}`;
}

function ago(seconds) {
  const minutes = Math.max(0, Math.round((Date.now() / 1000 - seconds) / 60));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  return minutes < 24 * 60 ? `${Math.round(minutes / 60)} h ago` : when(seconds);
}

async function send(path, body = {}) {
  const answer = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }).catch(() => { throw new Error("The TrueNAS doesn't answer"); });
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) throw new Error(data.error ?? "That didn't work");
  return data;
}

function onSubmit(form, work) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button:not([type])");
    const problem = form.querySelector(".error");
    problem.textContent = "";
    button.disabled = true;
    try {
      await work(Object.fromEntries(new FormData(form)));
      form.reset();
    } catch (error) {
      problem.textContent = `${error.message}.`;
    }
    button.disabled = false;
  });
}

// Signing in

let runsHere = false; // no laptop, so its code can't be asked for

function showDoor(setUp, reset = false, here = state?.here ?? runsHere) {
  runsHere = here;
  events?.close();
  events = null;
  closeLive();
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  $("#center").hidden = true;
  document.body.classList.remove("silent");
  document.title = "Secure Home";
  $("#door").hidden = false;
  $("#sign-in").hidden = !setUp || reset;
  $("#setup").hidden = setUp && !reset;
  $("#back").hidden = !reset;
  $("#setup-title").textContent = reset ? "Choose a new password" : "Get started";
  const who = $("#setup select");
  // For a new password, the question is only where the code comes from.
  who.parentElement.firstChild.textContent = reset ? "Where do you get the code? " : "Which computer runs the cameras? ";
  who.options[0].textContent = reset ? "From the app's log on this TrueNAS" : "This TrueNAS";
  who.options[1].textContent = reset ? "From the same laptop as before" : "A Secure Home laptop, which stays on";
  $("#setup-here p").hidden = reset;
  $("#setup-why").hidden = reset;
  // The log is the only place for a code when no laptop is connected.
  who.parentElement.hidden = reset && here;
  if (reset && here) who.value = "here";
  chooseWho();
  $(setUp && !reset ? "#sign-in input" : "#setup select").focus();
}

/** Only the fields that belong to the choice are shown and needed. */
function chooseWho() {
  const here = $("#setup select").value === "here";
  $("#setup-here").hidden = !here;
  $("#setup-laptop").hidden = here;
  for (const input of document.querySelectorAll("#setup-here input")) input.disabled = !here;
  for (const input of document.querySelectorAll("#setup-laptop input")) input.disabled = here;
}

async function start() {
  let answer;
  try {
    answer = await (await fetch("/api/start")).json();
  } catch {
    setTimeout(start, 5000);
    return;
  }
  if (answer.signed_in) enter();
  else showDoor(answer.set_up, false, answer.here);
}

function enter() {
  $("#door").hidden = true;
  $("#center").hidden = false;
  drawSound();
  listen();
  showExtras();
}

function listen() {
  events?.close();
  const source = events = new EventSource("/api/events");
  let heard = Date.now();
  source.onmessage = (event) => {
    heard = Date.now();
    draw(JSON.parse(event.data));
  };
  source.addEventListener("ping", () => { heard = Date.now(); });
  // The browser connects again by itself only after some problems, and a computer that
  // was asleep may not notice that the connection is gone.
  const watch = setInterval(async () => {
    if (events !== source) {
      clearInterval(watch);
      return;
    }
    if (Date.now() - heard < 40000 && source.readyState !== EventSource.CLOSED) return;
    $("#link").textContent = "The TrueNAS doesn't answer. Trying again";
    showTrouble("This page lost the TrueNAS", "What you see may be old, and no alerts arrive until it answers.");
    const answer = await fetch("/api/start").then((one) => one.json()).catch(() => null);
    if (events !== source || !answer) return;
    clearInterval(watch);
    if (answer.signed_in) listen();
    else showDoor(answer.set_up, false, answer.here);
  }, 5000);
}

// Sound

function readyForSound() {
  return audio?.state === "running";
}

async function allowSound() {
  audio ??= new AudioContext();
  await Promise.race([audio.resume(), new Promise((done) => { setTimeout(done, 500); })]);
  drawSound();
}

function drawSound() {
  // A browser only plays sound after a click on the page.
  $("#sound").textContent = readyForSound() ? "Test the sound" : "Turn on the sound";
  $("#sound").className = readyForSound() ? "quiet" : "";
}

function chime(times) {
  if (!readyForSound()) return;
  for (let i = 0; i < times * 2; i += 1) {
    const at = audio.currentTime + i * 0.35 + Math.floor(i / 2) * 0.3;
    const tone = audio.createOscillator();
    const volume = audio.createGain();
    tone.frequency.value = i % 2 ? 660 : 880;
    volume.gain.setValueAtTime(0.0001, at);
    volume.gain.exponentialRampToValueAtTime(0.5, at + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.32);
    tone.connect(volume).connect(audio.destination);
    tone.start(at);
    tone.stop(at + 0.35);
  }
}

// The page

const seenUntil = () => Number(localStorage.getItem(SEEN) ?? 0);
const isOpen = (alert) => !alert.quiet && alert.id > seenUntil() && Date.now() / 1000 - alert.time < 86400;

function showTrouble(title, text) {
  $("#trouble").hidden = !title;
  $("#trouble strong").textContent = title;
  $("#trouble span").textContent = text;
}

function draw(newest) {
  state = newest;
  const last = state.alerts[0]?.id ?? 0;
  // A laptop that was connected anew starts its list from the beginning.
  if (last < seenUntil()) localStorage.setItem(SEEN, 0);
  if (sounded !== null) {
    const fresh = state.alerts.filter((alert) => alert.id > sounded && !alert.quiet && state.time - alert.time < FRESH_SECONDS);
    if (fresh.length && !state.silent) chime(fresh.some((alert) => alert.urgent) ? 5 : 2);
  }
  sounded = last;

  document.body.classList.toggle("silent", state.silent);
  $("#silent").hidden = !state.silent;
  $("#link").textContent = state.connected ? (state.here ? "This TrueNAS runs the cameras" : `Connected to the ${source()}`)
    : `${state.problem ?? `Connecting to the ${source()}`}${state.problem ? `, last heard at ${when(state.heard)}` : ""}`;
  if (state.gone) {
    showTrouble(`The ${source()} stopped answering`, `Last heard at ${when(state.heard)}. The pictures below are old, and no camera alerts arrive until it is back.`);
  } else {
    showTrouble("", "");
  }
  drawNow();
  drawWall();
  drawRecordings();
  drawAlerts();
}

function drawNow() {
  const open = state.alerts.filter(isOpen);
  const box = $("#now");
  document.title = open.length ? `(${open.length}) Alert - Secure Home` : "Secure Home";
  box.className = `now${open.length ? " alerting" : state.connected ? "" : " unsure"}`;
  if (!open.length) {
    box.replaceChildren(make("div", {},
      make("h1", { textContent: state.connected ? "No open alerts" : `Waiting for the ${source()}` }),
      make("p", { textContent: state.alerts[0] ? `Last message: ${state.alerts[0].title}, ${ago(state.alerts[0].time)}` : "No alerts yet" })));
    return;
  }
  const [alert] = open;
  const actions = [];
  const clip = clipFor(alert);
  if (clip) {
    const play = make("button", { textContent: "Play the clip" });
    play.addEventListener("click", () => playClip(clip));
    actions.push(play);
  }
  const seen = make("button", { className: clip ? "quiet" : "", textContent: open.length > 1 ? `Mark all ${open.length} as seen` : "Mark as seen" });
  seen.addEventListener("click", () => {
    localStorage.setItem(SEEN, state.alerts[0].id);
    draw(state);
  });
  box.replaceChildren(
    make("div", {}, make("h1", { textContent: alert.title }),
      alert.text && make("p", { className: "text", textContent: alert.text }),
      make("p", { textContent: `${when(alert.time)}, ${ago(alert.time)}` })),
    ...actions, seen);
}

/** What the alert's camera recorded around that time. */
function clipFor(alert) {
  if (!alert.camera) return null;
  return state.recordings.find((item) => item.camera === alert.camera && Math.abs(item.time - alert.time) < 120) ?? null;
}

const windows = new Map();

function drawWall() {
  const wall = $("#wall");
  const names = state.cameras.map((camera) => camera.name);
  if (names.join() !== [...windows.keys()].join() || !wall.children.length) {
    closeLive();
    windows.clear();
    for (const name of names) windows.set(name, cameraWindow(name));
    wall.replaceChildren(...[...windows.values()].map(({ box }) => box));
    if (!names.length) {
      wall.append(make("p", { className: "hint", textContent: state.here
        ? "No cameras yet. Connect each one to your router's Wi-Fi with the Tapo app first. Then open the control center and choose Add a camera. It shows every step."
        : `No cameras yet. Add them on the ${source()}, and they appear here by themselves.` }));
    }
  }
  const alerting = new Set(state.alerts.filter(isOpen).map((alert) => alert.camera));
  for (const camera of state.cameras) {
    const shown = windows.get(camera.name);
    shown.camera = camera;
    shown.box.classList.toggle("alerting", alerting.has(camera.name));
    const source = camera.large ?? camera.picture;
    if (shown.source !== source) {
      shown.source = source;
      const next = source ? make("img", { src: source, alt: `Last picture from ${readable(camera.name)}` })
        : make("p", { className: "none", textContent: "No picture yet" });
      next.addEventListener("error", () => {
        shown.source = null; // tried again with the next news
        next.replaceWith(shown.picture = make("p", { className: "none", textContent: "No picture" }));
      });
      shown.picture.replaceWith(next);
      shown.picture = next;
    }
    shown.button.hidden = !camera.live;
  }
  drawAges();
}

/** Say on every window how old its picture is, so that nobody takes an old one for live. */
function drawAges() {
  for (const { camera, age } of windows.values()) {
    if (!camera) continue;
    const here = live?.name === camera.name ? live : null;
    const battery = camera.battery === null || camera.battery === undefined ? "" : `, battery ${camera.battery}%`;
    const picture = camera.time ? ago(camera.time) : "Nothing recorded yet";
    age.textContent = here?.playing ? "Live now" : here ? "Waking the camera"
      : (camera.current && state.connected ? "Now" : picture) + battery;
    age.classList.toggle("live", Boolean(here?.playing));
  }
}

function cameraWindow(name) {
  const shown = {
    picture: make("p", { className: "none", textContent: "No picture yet" }),
    source: null,
    age: make("small"),
    note: make("small"),
    button: make("button", { className: "quiet", textContent: "Go live" }),
  };
  shown.box = make("section", { className: "window" }, shown.picture,
    make("div", { className: "caption" }, make("div", {}, make("h2", { textContent: readable(name) }), shown.age, shown.note), shown.button));
  shown.button.addEventListener("click", () => {
    if (live?.name === name) closeLive();
    else goLive(name);
  });
  return shown;
}

/** End the live view, which lets the camera sleep again. */
function closeLive(reason = "") {
  if (!live) return;
  const { video, timer, name } = live;
  live = null;
  clearInterval(timer);
  video.removeAttribute("src"); // closes the connection
  video.load();
  video.remove();
  const shown = windows.get(name);
  if (shown) {
    shown.box.classList.remove("large");
    shown.button.textContent = "Go live";
    shown.note.textContent = reason;
  }
  drawAges();
}

function goLive(name) {
  closeLive();
  const shown = windows.get(name);
  const video = make("video", { autoplay: true, muted: true, playsInline: true });
  const view = { name, video, playing: false, position: 0, movedAt: 0 };
  live = view;
  shown.box.classList.add("large");
  shown.button.textContent = "Stop";
  shown.note.textContent = "Uses the camera's battery, so it stops by itself";
  video.addEventListener("error", async () => {
    if (live !== view) return;
    const { problem } = await fetch("/api/live-problem").then((answer) => answer.json()).catch(() => ({}));
    if (live === view) closeLive(view.playing ? "Live view ended" : problem ?? "The live video could not be shown");
  });
  video.addEventListener("ended", () => { if (live === view) closeLive("Live view ended"); });
  // A frozen picture looks the same as a live one, so watch that the video keeps moving.
  view.timer = setInterval(() => {
    const now = performance.now() / 1000;
    if (video.currentTime !== view.position) {
      view.position = video.currentTime;
      view.movedAt = now;
      if (!view.playing) {
        view.playing = true;
        shown.note.textContent = "";
        video.classList.add("playing");
        drawAges();
      }
    } else if (view.playing && now - view.movedAt > FROZEN_SECONDS) {
      closeLive("The live video stopped");
    }
  }, 500);
  shown.picture.after(video);
  video.src = shown.camera.live;
  drawAges();
}

let drawnRecordings = "";

function drawRecordings() {
  const now = JSON.stringify(state.recordings);
  if (now === drawnRecordings) return;
  drawnRecordings = now;
  $("#recordings").replaceChildren(...(state.recordings.length ? state.recordings.map((item) => {
    const image = item.picture && make("img", { src: item.picture, alt: "", loading: "lazy" });
    if (image) image.addEventListener("error", () => image.remove());
    const open = make("button", {}, make("span", { className: "picture" }, image),
      readable(item.camera), make("time", { textContent: `${when(item.time)}, ${item.what.toLowerCase()}` }));
    open.addEventListener("click", () => playClip(item));
    return open;
  }) : [make("p", { className: "hint", textContent: "Nothing recorded in the last 24 hours." })]));
}

function drawAlerts() {
  $("#alerts ol").replaceChildren(...(state.alerts.length ? state.alerts.map((alert) =>
    make("li", { className: isOpen(alert) ? "fresh" : "" },
      make("p", { textContent: alert.title }),
      alert.text && make("p", { className: "text", textContent: alert.text }),
      make("time", { textContent: when(alert.time) })))
    : [make("li", { className: "hint", textContent: "No alerts yet." })]));
}

function playClip(item) {
  closeLive();
  const dialog = $("#player");
  dialog.querySelector("video")?.remove();
  dialog.querySelector("h2").textContent = `${readable(item.camera)}, ${when(item.time)}`;
  const problem = dialog.querySelector(".error");
  problem.textContent = "";
  const video = make("video", { src: item.clip, controls: true, autoplay: true, playsInline: true });
  video.addEventListener("error", () => {
    problem.textContent = `The clip could not be played. The ${source()} may be off, or the clip was deleted.`;
  });
  problem.before(video);
  dialog.showModal();
}

// Phones, and the tunnel they use away from home

function drawPhones({ phones, code, seconds_left: left, tunnel }) {
  const box = $("#phones");
  box.querySelector("ul").replaceChildren(...phones.map((phone) => {
    const remove = make("button", { type: "button", className: "quiet", textContent: "Remove" });
    remove.addEventListener("click", () => changePhones("remove", { id: phone.id }));
    return make("li", {}, make("span", {}, phone.name, make("small", { textContent: `Connected ${when(phone.added)}` })), remove);
  }));
  const hint = $("#phone-code");
  hint.hidden = !code;
  const [address, shown] = hint.querySelectorAll("b");
  address.textContent = location.hostname;
  shown.textContent = code ?? "";
  hint.querySelector("span").textContent = Math.ceil((left ?? 0) / 60);
  $("#connect-phone").textContent = code ? "Make another code" : "Connect a phone";

  const link = $("#tunnel a");
  link.hidden = !tunnel.link;
  if (tunnel.link) link.href = tunnel.link;
  $("#tunnel p").textContent = tunnel.address
    ? `The encrypted tunnel is on. Phones that are connected use it by themselves, with Tailscale on the phone. From a computer with Tailscale, open https://${tunnel.address}:${location.port}`
    : tunnel.link ? "The encrypted tunnel is off. To turn it on, sign in with your Tailscale account. Then install Tailscale on the phone, with the same account."
      : tunnel.running ? "The encrypted tunnel is starting." : "The encrypted tunnel is not running. Restart the app on the TrueNAS.";
}

async function showPhones() {
  const answer = await fetch("/api/phones").catch(() => null);
  if (answer?.ok) drawPhones(await answer.json());
}

async function changePhones(action, body) {
  const problem = $("#phones .error");
  problem.textContent = "";
  try {
    drawPhones(await send(`/api/phones/${action}`, body));
  } catch (error) {
    problem.textContent = `${error.message}.`;
  }
}

$("#connect-phone").addEventListener("click", () => changePhones("code"));
setInterval(() => { if ($("#settings").open) { showPhones(); showExtras(); } }, 3000);

// The other parts of the app: copies of the clips, and plates and faces

const size = (bytes) => (bytes < 1e9 ? `${Math.round(bytes / 1e6)} MB` : `${(bytes / 1e9).toFixed(1)} GB`);

function drawExtra(section, text, values) {
  const [state, how] = $(section).querySelectorAll("p");
  state.textContent = text;
  how.hidden = !values;
  const places = [...how.querySelectorAll("b")].slice(1);
  if (values) places.forEach((place, index) => { place.textContent = values[index]; });
}

async function showExtras() {
  const answer = await fetch("/api/extras").catch(() => null);
  if (!answer?.ok) return;
  const { copies, plates, station } = await answer.json();
  drawStation(station);
  // Then the clips are in the control center. A Windows PC can still copy its own.
  const other = station.standby ? "PC" : "laptop";
  $("#older").hidden = !station.on;
  $("#open-saved").hidden = station.on && !copies?.clips;
  if (!copies) {
    drawExtra("#copies", "This part of the app is not running.");
  } else if (copies.connected) {
    drawExtra("#copies", `The ${other} is connected. ${copies.clips} clips and ${copies.reports} incident reports are here, ${size(copies.bytes)} of at most ${size(copies.limit)}.`);
  } else {
    drawExtra("#copies", `Each clip can be copied to this TrueNAS, so that it is not lost with the ${other}.${station.standby ? " You can then also watch them here while the PC is off." : ""}`, [location.hostname, copies.code]);
  }
  const faces = $("#faces");
  faces.hidden = !plates?.ready;
  faces.querySelector("a").href = `https://${location.hostname}:8971/faces`;
  faces.querySelectorAll("b")[1].textContent = plates?.owner_password ?? "";
  if (station.on) {
    drawExtra("#plates", "This TrueNAS reads them in its recordings, a little later than it records, because cameras and alerts come first. Look under Vehicles and Incidents in the control center. The Windows PC passes on the names and photos you added there.");
  } else if (!plates) {
    drawExtra("#plates", "This starts by itself once this TrueNAS has cameras.");
  } else if (plates.ready) {
    drawExtra("#plates", plates.cameras.length
      ? `It is running, and looks at ${plates.cameras.map(readable).join(", ")}.`
      : "It is running. The cameras appear here a few minutes after the laptop is connected to it.",
    [location.hostname, plates.user, plates.password]);
  } else {
    drawExtra("#plates", plates.problem || "It is starting. The first time takes several minutes.");
  }
}

const STATIONS = {
  off: "A laptop runs them.",
  missing: "This TrueNAS is getting ready to run them.",
  downloading: "This TrueNAS is downloading the camera program. That takes a few minutes, once.",
  on: "The camera program is starting.",
  ready: "This TrueNAS runs them. No other computer has to stay on.",
};

function drawStation({ on, state: now, problem, rival, port, standby }) {
  const box = $("#station");
  box.querySelector("p").textContent = problem ? `${problem}.` : STATIONS[now] ?? "The camera program is starting.";
  if (standby && on && !problem) {
    box.querySelector("p").textContent = standby.mine
      ? `The Windows PC at ${standby.address} is offline, so this TrueNAS runs them until it is back.`
      : now === "ready"
        ? `The Windows PC at ${standby.address} runs them. This TrueNAS takes over by itself when the PC goes offline.`
        : `The Windows PC at ${standby.address} runs them. ${STATIONS[now] ?? ""} After that, it can take over.`;
    if (standby.problem) box.querySelector("p").textContent += ` ${standby.problem}.`;
  }
  box.querySelector(".on p").firstChild.data = standby
    ? "Cameras and alert hours are set on the PC. For what this TrueNAS recorded, with its incidents and cases, open the "
    : "To add or remove cameras, and for alert hours, incidents and cases, open the ";
  box.querySelector(".pc").hidden = Boolean(standby);
  box.querySelector("details").hidden = Boolean(standby);
  box.querySelector(".off").hidden = on;
  box.querySelector(".on").hidden = !on;
  for (const place of box.querySelectorAll(".here")) place.textContent = location.hostname;
  box.querySelector(".on a").href = `https://${location.hostname}:${port}/`;
  if (rival) box.querySelector("p").textContent += " But the laptop also connects to its cameras, so both lose the connection again and again. Let it hand them over, as below.";
  if (rival) box.querySelector("details").open = true;
  $("#open-control").hidden = now !== "ready";
  $("#open-control").href = `https://${location.hostname}:${port}/`;
  $("#laptop").hidden = on;
  $("#copies").hidden = on && !standby;
}

async function changeStation(on) {
  const problem = $("#station .error");
  problem.textContent = "";
  try {
    drawStation(await send("/api/station", { on }));
  } catch (error) {
    problem.textContent = `${error.message}.`;
  }
}

$("#station .off button").addEventListener("click", () => changeStation(true));
$("#station .on button").addEventListener("click", () => {
  if (confirm("The cameras stop recording here until the laptop runs them again. Their recordings stay. Go on?")) changeStation(false);
});
$("#setup select").addEventListener("change", chooseWho);

async function openSaved() {
  const dialog = $("#saved");
  const choice = dialog.querySelector("select");
  dialog.querySelector(".error").textContent = "";
  dialog.querySelector("ul").replaceChildren();
  choice.replaceChildren();
  dialog.showModal();
  const days = await fetch("/api/copies").then((answer) => (answer.ok ? answer.json() : [])).catch(() => []);
  dialog.querySelector("label").hidden = !days.length;
  if (!days.length) {
    dialog.querySelector(".error").textContent = "Nothing has been copied here yet. Settings says how to turn it on.";
    return;
  }
  choice.append(...days.map((day) => make("option", {
    value: day,
    textContent: new Date(`${day}T12:00`).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric", year: "numeric" }),
  })));
  showDay();
}

async function showDay() {
  const dialog = $("#saved");
  const day = dialog.querySelector("select").value;
  const items = await fetch(`/api/copies/${day}`).then((answer) => (answer.ok ? answer.json() : [])).catch(() => []);
  if (dialog.querySelector("select").value !== day) return;
  dialog.querySelector("ul").replaceChildren(...items.map((item) => {
    const save = make("a", { href: item.address, download: item.name, textContent: "Save" });
    const text = `${item.time}, ${item.report ? "incident report" : readable(item.camera)}`;
    if (item.report) return make("li", {}, make("span", { textContent: text }), save);
    const play = make("button", { className: "quiet", textContent: "Play" });
    play.addEventListener("click", () => {
      const video = dialog.querySelector("video");
      dialog.querySelector(".error").textContent = "";
      video.hidden = false;
      video.src = item.address;
      video.play().catch(() => {});
    });
    return make("li", {}, make("span", { textContent: text }), play, save);
  }));
}

function closeSaved() {
  const video = $("#saved video");
  video.hidden = true;
  video.removeAttribute("src");
  video.load();
}

$("#open-saved").addEventListener("click", openSaved);
$("#saved select").addEventListener("change", () => { closeSaved(); showDay(); });
$("#saved").addEventListener("close", closeSaved);
$("#saved video").addEventListener("error", () => {
  if ($("#saved video").hasAttribute("src")) $("#saved .error").textContent = "This copy could not be played. Save it instead.";
});
$("#player").addEventListener("close", () => {
  const video = $("#player video");
  video?.removeAttribute("src");
  video?.load();
  video?.remove();
});
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}
$("#open-settings").addEventListener("click", () => {
  $("#laptop input").value = state?.address ?? "";
  showPhones();
  showExtras();
  $("#settings").showModal();
});
$("#sound").addEventListener("click", async () => {
  await allowSound();
  chime(1);
});
$("#forgot").addEventListener("click", () => showDoor(true, true));
$("#back").addEventListener("click", () => showDoor(true));
$("#sign-out").addEventListener("click", async () => {
  await send("/api/sign-out").catch(() => {});
  showDoor(true);
});
onSubmit($("#sign-in"), async (fields) => {
  allowSound();
  await send("/api/sign-in", fields);
  enter();
});
onSubmit($("#setup"), async (fields) => {
  allowSound();
  const { who, log_code: code, ...rest } = fields;
  await send("/api/setup", who === "here" ? { ...rest, here: true, code } : rest);
  sounded = null;
  enter();
});
onSubmit($("#laptop"), async (fields) => {
  await send("/api/laptop", fields);
  $("#settings").close();
});
onSubmit($("#password"), async (fields) => {
  await send("/api/password", fields);
  $("#settings").close();
  listen();
});
setInterval(() => { if (state && !$("#center").hidden) { drawAges(); drawNow(); showExtras(); } }, 30000);
start();
