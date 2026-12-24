// The Cameras page: every camera at once, one large and the others beside it.
// The windows show each camera's latest picture. "Go live" wakes one camera at a time.

import { ago, capital, clockTime, image, make, readable } from "./watch.js";

const FROZEN_SECONDS = 4;
const DAY_SECONDS = 24 * 3600;
const LARGE = "large-camera";

let windows = [];
let live = null;
let large = localStorage.getItem(LARGE);
let shownIn = null;

function age(camera, now) {
  if (camera.current) return "Picture from the last minute";
  if (!camera.time) return "";
  if (now - camera.time < DAY_SECONDS) return `Picture from ${ago(camera.time, now)}`;
  const day = new Date(camera.time * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return `Picture from ${day}, ${clockTime(camera.time)}`;
}

/** Say on every window how old its picture is, so that nobody takes an old one for live. */
export function showAges() {
  const now = Date.now() / 1000;
  for (const { camera, badge, media } of windows) {
    const here = live?.name === camera.name ? live : null;
    const text = here?.playing ? "Live now" : [age(camera, now), here && "waking the camera"].filter(Boolean).join(", ");
    badge.textContent = capital(text);
    badge.hidden = !text;
    media.classList.toggle("is-live", Boolean(here?.playing));
  }
}

function arrange() {
  if (!windows.some(({ camera }) => camera.name === large)) large = windows[0]?.camera.name;
  for (const { camera, box } of windows) box.classList.toggle("large", camera.name === large);
}

export function enlarge(name) {
  large = name;
  localStorage.setItem(LARGE, name);
  if (live && live.name !== name) closeLive();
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
  }
  showAges();
}

function goLive({ camera, media, button, note }) {
  enlarge(camera.name);
  closeLive();
  const video = make("video", { autoplay: true, muted: true });
  const view = { name: camera.name, video, playing: false, movedAt: 0, position: 0 };
  live = view;
  button.textContent = "Stop";
  note.textContent = "Live view uses the camera's battery. It stops by itself after 2 minutes.";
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
  video.src = `/live/${camera.name}.mp4?${Date.now()}`;
  showAges();
}

function cameraWindow(camera) {
  const name = capital(readable(camera.name));
  const badge = make("span", { className: "age" });
  const picture = make("button", { type: "button", className: "picture", ariaLabel: `Make ${name} the large window` },
    camera.large ? image(camera.large, "", "No picture") : make("p", { textContent: "No picture yet" }));
  const media = make("div", { className: "media" }, picture, badge);
  const note = make("small", { role: "status" });
  const button = camera.can_go_live ? make("button", { type: "button", className: "quiet", textContent: "Go live" }) : null;
  const box = make("section", { className: "window" }, media,
    make("div", { className: "under" }, make("div", {}, make("h2", { textContent: name }), note), button));
  const shown = { camera, box, media, badge, button, note };
  picture.addEventListener("click", () => enlarge(camera.name));
  button?.addEventListener("click", () => {
    if (live?.name === camera.name) closeLive();
    else goLive(shown);
  });
  return shown;
}

/** Draw the windows. The caller only calls this when a camera or its picture has changed. */
export function drawViews(root, cameras) {
  const before = new Map(windows.map((shown) => [shown.camera.name, shown]));
  const names = cameras.map(({ name }) => name).join();
  if (shownIn === names) {
    // Keep the windows, so that a new picture does not end a live view.
    for (const camera of cameras) {
      const shown = before.get(camera.name);
      const changed = camera.large !== shown.camera.large;
      shown.camera = camera;
      if (changed) {
        const picture = shown.media.querySelector(".picture");
        picture.replaceChildren(image(camera.large, "", "No picture"));
      }
    }
    return;
  }
  closeLive();
  shownIn = names;
  windows = cameras.map(cameraWindow);
  root.dataset.count = Math.min(cameras.length, 3);
  root.replaceChildren(...(windows.length
    ? windows.map(({ box }) => box)
    : [make("p", { className: "hint", textContent: "No cameras yet. Add them on the System page." })]));
  arrange();
}
