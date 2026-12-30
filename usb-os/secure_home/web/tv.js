// The page on a TV: large, and nothing on it can or has to be pressed. It shows each camera's
// latest picture, and by itself the live video, the clip and what to do when there is an alert.

import { checks } from "./charts.js";
import { ago, alertTitle, capital, clockTime, describe, detail, image, make, newestAlert, pictureFor, readable } from "./watch.js";

const REFRESH_SECONDS = 5;
// Pictures and activity take more work than the news.
const PICTURES_SECONDS = 20;
// Nobody can press "Mark as seen" on a TV, so an alert leaves the middle by itself. It stays
// open on the laptop and is still named at the top.
const FRESH_SECONDS = 10 * 60;
const FROZEN_SECONDS = 4;
const LOST_SECONDS = 30;
const CLIP_PLAYS = 3;
// How long after a movement its clip can take to be saved
const CLIP_SECONDS = 90;
const LOG_LINES = 4;
// The same picture for months can burn into some TVs.
const MOVE_SECONDS = 300;
const PLACES = [[0, 0], [6, 0], [6, 6], [0, 6]];
const RELOAD_SECONDS = 24 * 3600;

const $ = (selector) => document.querySelector(selector);
const root = document.documentElement;
const startedAt = performance.now() / 1000;
let status = null;
let watched = { at: -Infinity, cameras: [], activity: [], overview: null, alerts: "" };
let heardAt = startedAt;
let moved = null; // the newest movement the server told about, shown before there is a clip
let live = null;
let shown = null; // what the large picture was made for
const drawn = {};

const uptime = () => performance.now() / 1000;

async function get(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response.json();
}

function changed(part, ...data) {
  const now = JSON.stringify(data);
  if (drawn[part] === now) return false;
  drawn[part] = now;
  return true;
}

const placeName = (name) => capital(readable(name));

/** The alert to put in the middle: a sensor's, or else movement at a camera in the alert hours. */
function freshAlert() {
  if (status.silent) return null;
  const fresh = Object.fromEntries(Object.entries(status.alerts)
    .filter(([, alert]) => status.time - Math.max(alert.start, alert.end ?? 0) < FRESH_SECONDS));
  const alert = newestAlert(fresh);
  if (alert) return { ...alert, title: alertTitle(alert), seen: pictureFor(alert, watched.activity) };
  const seen = watched.activity.find((item) => item.kind === "camera" && !item.name);
  const movement = [moved, seen && { place: seen.place, start: seen.time }]
    .filter((one) => one && status.may_alert && status.time - one.start < FRESH_SECONDS)
    .sort((a, b) => b.start - a.start)[0];
  if (!movement) return null;
  // The clip of this movement, which is there a little after the live video
  const clip = watched.activity.find((item) =>
    item.kind === "camera" && item.place === movement.place && Math.abs(item.time - movement.start) < 60);
  return { kind: "movement", ...movement, title: `${clip ? describe(clip) : "Movement"} at ${readable(movement.place)}`, seen: clip ?? null };
}

function openAlerts() {
  return Object.entries(status.alerts).map(([kind, alert]) => ({ ...alert, kind })).sort((a, b) => b.start - a.start);
}

/** The words at the top: the first line, and a smaller one under it. */
function headline(alert) {
  if (status.silent) {
    return ["Silent mode is on. You won't be alerted", "Everything is still recorded. Turn alerts back on at the laptop."];
  }
  if (live?.playing && live.camera !== alert?.place) return [`Movement at ${readable(live.camera)}`, "Live now"];
  if (alert) {
    const when = `${clockTime(alert.start)}, ${ago(alert.start, status.time)}`;
    return [alert.title, live?.playing ? "Live now" : when];
  }
  const [open] = openAlerts();
  if (open) return ["Nothing new", `Earlier: ${alertTitle(open)}, ${clockTime(open.start)}. See it on the laptop.`];
  const [newest] = watched.activity;
  return ["No open alerts", newest
    ? `Last activity: ${describe(newest).toLowerCase()}${newest.place ? ` at ${readable(newest.place)}` : ""}, ${ago(newest.time, status.time)}`
    : "Nothing seen in the last 24 hours"];
}

function showTop(alert) {
  const lost = uptime() - heardAt > LOST_SECONDS;
  const red = !lost && !status?.silent && Boolean(alert || live?.playing);
  root.classList.toggle("lost", lost);
  root.classList.toggle("silent", !lost && Boolean(status?.silent));
  root.classList.toggle("alert", red);
  root.classList.toggle("live", Boolean(live?.playing));
  const [title, under] = lost ? ["This screen is not up to date", "Secure Home is not answering. It keeps trying by itself."]
    : status ? headline(alert) : ["Starting", ""];
  $("#title").textContent = title;
  $("#under").textContent = under;
}

function showCameras() {
  const { cameras } = watched;
  const newest = cameras.reduce((best, one) => ((one.time ?? 0) > (best?.time ?? 0) ? one : best), cameras[0]);
  const minute = Math.floor(status.time / 60);
  if (!changed("cameras", cameras, status.mode, minute)) return;
  const wall = $("#cameras");
  wall.dataset.count = cameras.length;
  const old = new Map([...wall.querySelectorAll(".camera")].map((box) => [box.dataset.source, box.querySelector("img")]));
  wall.replaceChildren(...cameras.map((camera) => {
    const source = camera.large ?? camera.picture ?? "";
    // The same picture is kept, so that it does not blink.
    const picture = old.get(source) ?? (source ? image(source, "", "No picture") : make("p", { textContent: "No picture yet" }));
    if (picture.loading) picture.loading = "eager";
    const age = camera.current ? "last minute" : camera.time ? ago(camera.time, status.time) : "";
    const box = make("div", { className: camera === newest ? "camera newest" : "camera" }, picture,
      make("p", { className: "name", textContent: placeName(camera.name) }));
    box.lastChild.append(make("span", { textContent: age }));
    box.dataset.source = source;
    return box;
  }));
  if (!cameras.length) {
    wall.append(make("p", { textContent: status.mode === "screen" ? "The cameras are on the other computer." : "No cameras yet. Add them at the laptop, on the System page." }));
  }
}

/** The large picture next to an alert: live video first, then the clip a few times, then a still. */
function showPicture(alert) {
  const box = $("#picture");
  const seen = alert?.seen;
  root.classList.toggle("pictured", Boolean(live?.playing || seen));
  box.hidden = !live && !seen;
  $("#cameras").hidden = Boolean(live?.playing || seen);
  // While a camera wakes up, its last picture is still on the wall.
  if (live && !live.playing && !seen) box.hidden = true;
  if (live) return;
  const source = seen ? seen.clip ?? seen.large ?? seen.picture : null;
  if (shown === source) return;
  shown = source;
  for (const video of box.querySelectorAll("video")) stop(video);
  if (!seen) {
    box.replaceChildren();
    return;
  }
  box.replaceChildren(image(seen.large ?? seen.picture, "", "No picture"),
    make("p", { className: "name", textContent: `${placeName(seen.place)}, ${clockTime(seen.time)}` }));
  if (seen.clip) box.insertBefore(clipVideo(seen.clip), box.lastChild);
}

function clipVideo(source) {
  const video = make("video", { autoplay: true, muted: true, src: source });
  let plays = 0;
  video.addEventListener("playing", () => video.classList.add("playing"));
  video.addEventListener("ended", () => {
    plays += 1;
    if (plays < CLIP_PLAYS) video.play();
    else stop(video);
  });
  video.addEventListener("error", () => video.remove()); // the still is behind it
  return video;
}

function stop(video) {
  video.removeAttribute("src"); // closes the connection
  video.load();
  video.remove();
}

function showFacts(alert) {
  const facts = $("#facts");
  facts.hidden = !alert && !live?.playing;
  if (facts.hidden) return;
  const others = openAlerts().filter((one) => alertTitle(one) !== alert?.title
    && status.time - Math.max(one.start, one.end ?? 0) < FRESH_SECONDS);
  const todo = alert?.kind === "power" ? null
    : alert && alert.night !== false && alert.kind !== "movement" ? "Call the police before anyone goes out there."
      : "Check the cameras. Do not go out.";
  const lines = [
    todo && ["todo", todo],
    alert?.detail && ["", alert.detail],
    alert?.seen?.plate && ["", `Plate ${alert.seen.plate}`],
    alert?.kind === "incident" && ["", `Score ${alert.score} of 100`],
    alert?.distance && ["", `Distance: ${alert.distance}`],
    ...others.map((one) => ["", `Also: ${alertTitle(one)}, ${clockTime(one.start)}`]),
  ].filter(Boolean);
  if (changed("facts", lines)) facts.replaceChildren(...lines.map(([className, textContent]) => make("p", { className, textContent })));
}

function showLists() {
  const { activity, overview, cameras } = watched;
  if (!overview) return;
  const log = activity.slice(0, LOG_LINES).map((item) => [clockTime(item.time), describe(item), detail(item)]);
  // What needs somebody comes first.
  const order = (row) => (row.good === false ? 0 : row.good === null ? 2 : 1);
  const rows = checks(status, overview, cameras).sort((a, b) => order(a) - order(b));
  const left = rows.slice(LOG_LINES).length;
  if (!changed("lists", log, rows)) return;
  $("#log").replaceChildren(...(log.length ? log.map(([time, what, where]) => make("li", {},
    make("time", { textContent: time }), make("span", { textContent: where ? `${what}, ${where}` : what })))
    : [make("li", { textContent: "Nothing yet" })]));
  $("#checks").replaceChildren(...rows.slice(0, left ? LOG_LINES - 1 : LOG_LINES).map(({ name, good, text, level = null, unit }) =>
    make("li", { className: good === false ? "bad" : "" }, make("b", { textContent: name }),
      make("span", { textContent: level === null ? text : `${text}, ${level}% ${unit}` }))));
  if (left) {
    const hidden = rows.slice(LOG_LINES - 1);
    const bad = hidden.filter(({ good }) => good === false).length;
    $("#checks").append(make("li", { className: bad ? "bad" : "", textContent: bad ? `${bad} more ${bad === 1 ? "needs" : "need"} attention` : `${hidden.length} more, nothing needs attention` }));
  }
}

function draw() {
  const alert = status && freshAlert();
  showTop(alert);
  if (!status) return;
  showCameras();
  showPicture(alert);
  showFacts(alert);
  showLists();
}

async function loadPictures() {
  // A new alert should not wait for its picture.
  const alerts = JSON.stringify(Object.values(status.alerts).map(({ start }) => start));
  // Nor should the clip of the movement that was just shown live.
  const waiting = moved && status.time - moved.start < CLIP_SECONDS
    && !watched.activity.some((item) => item.place === moved.place && Math.abs(item.time - moved.start) < 60);
  if (!waiting && uptime() - watched.at < PICTURES_SECONDS && watched.alerts === alerts) return;
  const [seen, overview] = await Promise.all([get("/api/watch"), get("/api/overview")]);
  watched = { ...seen, overview, alerts, at: uptime() };
}

async function refresh() {
  status = await get("/api/tv");
  heardAt = uptime();
  if (status.silent) closeLive();
  draw();
  await loadPictures();
  draw();
}

/** Show the video that is being recorded anyway. It never wakes a camera by itself. */
function goLive({ id, camera }) {
  if (live) return;
  const box = $("#picture");
  const video = make("video", { autoplay: true, muted: true });
  const view = { camera, video, playing: false, movedAt: 0, position: 0 };
  live = view;
  shown = null;
  for (const old of box.querySelectorAll("video")) stop(old);
  const end = () => { if (live === view) closeLive(); };
  video.addEventListener("error", end);
  video.addEventListener("ended", end);
  // A frozen picture looks the same as a live one, so watch that the video keeps moving.
  view.timer = setInterval(() => {
    if (video.currentTime !== view.position) {
      view.position = video.currentTime;
      view.movedAt = uptime();
      if (!view.playing) {
        view.playing = true;
        video.classList.add("playing");
        box.replaceChildren(video, make("p", { className: "name", textContent: `${placeName(camera)}, live` }));
        draw();
      }
    } else if (view.playing && uptime() - view.movedAt > FROZEN_SECONDS) end();
  }, 250);
  box.append(video);
  video.src = `/live/${camera}.mp4?motion=${id}`;
  draw();
}

function closeLive() {
  if (!live) return;
  const { video, timer } = live;
  live = null;
  clearInterval(timer);
  stop(video);
  $("#picture").replaceChildren();
  watched.at = -Infinity; // the clip is saved about now
  draw();
}

function noticed(motion) {
  if (status?.silent || (moved && motion.id <= moved.id)) return;
  moved = { id: motion.id, place: motion.camera, start: motion.id / 1000 };
  goLive(motion);
}

/** Hear about movement at once. The server holds each request until there is some. */
async function waitForMotion() {
  while (true) {
    try {
      const { motion_live: motion } = await get(`/api/motion-live?after=${moved?.id ?? 0}`);
      if (motion) noticed(motion);
    } catch (problem) {
      console.error(problem); // the control center is restarting
      await new Promise((resolve) => { setTimeout(resolve, REFRESH_SECONDS * 1000); });
    }
  }
}

async function keepRefreshing() {
  try {
    await refresh();
  } catch (problem) {
    console.error(problem); // the control center is restarting
    draw();
  }
  setTimeout(keepRefreshing, REFRESH_SECONDS * 1000);
}

function tick() {
  const now = new Date();
  $("#clock time").textContent = clockTime(now / 1000);
  $("#clock p").textContent = now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
  const [x, y] = PLACES[Math.floor(uptime() / MOVE_SECONDS) % PLACES.length];
  $("#screen").style.translate = `${x}px ${y}px`;
  // A fresh start once a day, because nobody can restart this page by hand.
  if (uptime() - startedAt > RELOAD_SECONDS && !live && !root.classList.contains("alert") && uptime() - heardAt < LOST_SECONDS) location.reload();
}

tick();
setInterval(tick, 1000);
keepRefreshing();
waitForMotion();
