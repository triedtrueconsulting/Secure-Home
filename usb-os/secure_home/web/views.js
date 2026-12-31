// Every camera at once, one large and the others beside it. The Watch and Cameras pages share
// these windows, which show each camera's latest picture. "Go live" wakes one camera at a time.

import { ago, capital, clockTime, image, make, readable } from "./watch.js";

const FROZEN_SECONDS = 4;
const DAY_SECONDS = 24 * 3600;
const LARGE = "large-camera";

let windows = [];
let live = null;
let large = localStorage.getItem(LARGE);
let shownIn = null;
let alerting = null; // what a camera saw of the open alert
let clip = null;

function age(camera, now) {
  if (camera.current) return "last minute";
  if (!camera.time) return "";
  if (now - camera.time < DAY_SECONDS) return ago(camera.time, now);
  const day = new Date(camera.time * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return `${day}, ${clockTime(camera.time)}`;
}

/** Say on every window how old its picture is, so that nobody takes an old one for live. */
export function showAges() {
  const now = Date.now() / 1000;
  for (const { camera, badge, media } of windows) {
    const here = live?.name === camera.name ? live : null;
    const old = alerting?.place === camera.name ? `alert at ${clockTime(alerting.time)}` : age(camera, now);
    badge.textContent = here?.playing ? "live now"
      : clip?.name === camera.name ? `clip from ${clockTime(clip.time)}`
        : [old, here && "waking the camera"].filter(Boolean).join(", ");
    media.classList.toggle("is-live", Boolean(here?.playing));
  }
}

function arrange() {
  if (!windows.some(({ camera }) => camera.name === large)) large = windows[0]?.camera.name;
  for (const { camera, box } of windows) box.classList.toggle("large", camera.name === large);
}

export function enlarge(name) {
  for (const { note } of windows) note.textContent = "";
  large = name;
  localStorage.setItem(LARGE, name);
  if (live && live.name !== name) closeLive();
  if (clip && clip.name !== name) closeClip();
  arrange();
}

/** End the live view, which lets the camera sleep again. */
export function closeLive(reason = "") {
  if (!live) return;
  const { video, timer, name } = live;
  live = null;
  clearInterval(timer);
  video.removeAttribute("src"); // closes the connection
  video.load();
  video.remove();
  const shown = windows.find(({ camera }) => camera.name === name);
  if (shown) {
    shown.button.textContent = "Go live";
    shown.note.textContent = reason;
    shown.keep.hidden = true;
  }
  showAges();
}

function goLive({ camera, media, button, note, keep }, motion = null) {
  enlarge(camera.name);
  closeLive();
  closeClip();
  const video = make("video", { autoplay: true, muted: true });
  const view = { name: camera.name, video, playing: false, movedAt: 0, position: 0 };
  live = view;
  button.textContent = "Stop";
  note.textContent = motion ? "Opened by movement. Stops after 30 seconds."
    : "Live view uses the camera's battery. It stops by itself after 2 minutes.";
  keep.hidden = !motion;
  video.addEventListener("error", async () => {
    if (live !== view) return;
    const started = view.playing;
    const { problem } = await fetch("/api/live").then((answer) => answer.json()).catch(() => ({}));
    if (live === view) closeLive(started ? "Live view ended." : `${problem ?? "The live video could not be shown"}.`);
  });
  video.addEventListener("ended", () => { if (live === view) closeLive("Live view ended."); });
  // A frozen picture looks the same as a live one, so watch that the video keeps moving.
  view.timer = setInterval(() => {
    const now = performance.now() / 1000;
    if (video.currentTime !== view.position) {
      view.position = video.currentTime;
      view.movedAt = now;
      if (!view.playing) {
        view.playing = true;
        video.classList.add("playing");
        showAges();
      }
    } else if (view.playing && now - view.movedAt > FROZEN_SECONDS) {
      closeLive("The live video stopped.");
    }
  }, 500);
  media.append(video);
  video.src = `/live/${camera.name}.mp4?${motion ? `motion=${motion}` : Date.now()}`;
  showAges();
}

/** Show the picture of the open alert in its camera's window until the alert is seen. */
export function showAlert(seen) {
  const same = seen?.id === alerting?.id && seen?.time === alerting?.time;
  alerting = seen;
  if (!same) {
    large = seen?.place ?? localStorage.getItem(LARGE);
    for (const shown of windows) showPicture(shown);
    arrange();
  }
  for (const { camera, box } of windows) box.classList.toggle("alerting", camera.name === alerting?.place);
  showAges();
}

/**
 * Show a camera that movement has woken. By itself it never interrupts what someone is
 * watching. When someone chose it, it is an ordinary live view, so it also works late.
 */
export function watchMotion({ id, camera: name }, chosen) {
  const shown = windows.find(({ camera }) => camera.name === name);
  if (shown?.button && (chosen || (!live && !clip))) goLive(shown, chosen ? null : id);
}

export function closeClip() {
  if (!clip) return;
  const { video, name } = clip;
  clip = null;
  video.removeAttribute("src");
  video.load();
  video.remove();
  const shown = windows.find(({ camera }) => camera.name === name);
  if (shown?.button) shown.button.textContent = "Go live";
  showAges();
}

/** Play a clip in its camera's window. */
export function playClip({ place, clip: source, time }) {
  const shown = windows.find(({ camera }) => camera.name === place);
  if (!shown) return;
  enlarge(place);
  closeLive();
  closeClip();
  shown.note.textContent = "";
  const video = make("video", { className: "playing clip", src: source, controls: true, autoplay: true });
  const playing = { name: place, time, video };
  clip = playing;
  video.addEventListener("error", () => {
    if (clip !== playing) return;
    closeClip();
    shown.note.textContent = "The clip could not be played. It may have been deleted.";
  });
  if (shown.button) shown.button.textContent = "Close the clip";
  shown.media.append(video);
  showAges();
}

function showPicture({ camera, picture }) {
  const source = alerting?.place === camera.name ? alerting.large ?? alerting.picture : camera.large;
  if (picture.dataset.source === source) return;
  picture.dataset.source = source;
  picture.replaceChildren(source ? image(source, "", "No picture") : make("p", { textContent: "No picture yet" }));
}

function cameraWindow(camera) {
  const name = capital(readable(camera.name));
  const badge = make("span", { className: "age" });
  const picture = make("button", { type: "button", className: "picture", ariaLabel: `Make ${name} the large window` });
  const media = make("div", { className: "media" }, picture);
  const note = make("small", { role: "status" });
  const button = camera.can_go_live ? make("button", { type: "button", className: "quiet", textContent: "Go live" }) : null;
  const keep = make("button", { type: "button", className: "quiet", textContent: "Keep watching", hidden: true });
  const box = make("section", { className: "window" }, media,
    make("div", { className: "caption" }, make("div", {}, make("h2", { textContent: name }), badge, note), make("span", { className: "actions" }, keep, button)));
  const shown = { camera, box, media, picture, badge, button, note, keep };
  showPicture(shown);
  keep.addEventListener("click", () => goLive(shown));
  picture.addEventListener("click", () => enlarge(camera.name));
  button?.addEventListener("click", () => {
    if (clip?.name === camera.name) closeClip();
    else if (live?.name === camera.name) closeLive();
    else goLive(shown);
  });
  return shown;
}

/** Draw the windows. The caller only calls this when a camera or its picture has changed. */
export function drawViews(root, cameras, none) {
  const before = new Map(windows.map((shown) => [shown.camera.name, shown]));
  const names = cameras.map(({ name }) => name).join();
  if (shownIn === names) {
    // Keep the windows, so that a new picture does not end a live view.
    for (const camera of cameras) {
      const shown = before.get(camera.name);
      shown.camera = camera;
      showPicture(shown);
    }
    return;
  }
  closeLive();
  closeClip();
  shownIn = names;
  windows = cameras.map(cameraWindow);
  root.dataset.count = Math.min(cameras.length, 3);
  root.replaceChildren(...(windows.length
    ? windows.map(({ box }) => box)
    : [typeof none === "string" ? make("p", { className: "hint", textContent: none }) : none]));
  arrange();
}
