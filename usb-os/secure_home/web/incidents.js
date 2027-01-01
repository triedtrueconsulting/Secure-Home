// The Incidents page: every visit with its score, one timeline for each, and the police copy.
import { clockTime, distanceMark, make, plate, scoreLine } from "./watch.js";

const SOURCES = { camera: "Camera", tapo: "Tapo clip", wifi: "Wi-Fi", bluetooth: "Bluetooth" };
const FRIGATE = {
  "needs sign-in": "Frigate asks for a sign-in, so camera events are missing here. Enter an account under Settings.",
  "sign-in refused": "Frigate did not accept that user name and password, so camera events are missing here. Enter them again under Settings.",
  "not reachable": "Frigate is not answering, so camera events may be missing here. They are added when it is back.",
};
const SVG = "http://www.w3.org/2000/svg";

export const day = (seconds) => new Date(seconds * 1000).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
const exact = (seconds) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
const size = (bytes) => (bytes < 1e6 ? "under 1 MB" : `${Math.round(bytes / 1e6)} MB`);

async function ask(path, body) {
  const response = await fetch(`/api/incidents${path}`, body && {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  return answer;
}

export function button(text, action, props = {}) {
  const element = make("button", { type: "button", textContent: text, ...props });
  element.addEventListener("click", action);
  return element;
}

function drawn(tag, attributes, ...children) {
  const element = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.append(...children);
  return element;
}

/** The property sketch: a dot for each place, and the order in which things happened there. */
function sketch(places, visited = []) {
  const map = drawn("svg", { viewBox: "0 0 100 60", class: "sketch", role: "img", "aria-label": "Sketch of the property" });
  const spots = new Map(places.filter((p) => p.x !== null).map((p) => [p.name, [p.x, p.y * 0.6]]));
  const route = visited.filter((name) => spots.has(name));
  if (route.length > 1) map.append(drawn("polyline", { points: route.map((name) => spots.get(name).join()).join(" ") }));
  for (const [name, [x, y]] of spots) {
    const order = route.flatMap((place, index) => (place === name ? [index + 1] : []));
    const right = x > 70;
    map.append(
      drawn("circle", { cx: x, cy: y, r: order.length ? 2.6 : 1.4, class: order.length ? "visited" : "" }),
      drawn("text", { x: right ? x - 4 : x + 4, y: y + 1.1, "text-anchor": right ? "end" : "start" },
        order.length ? `${order.join(", ")}. ${name}` : name));
  }
  return map;
}

/** Do something, and show under the button what went wrong. */
export function doing(problem, action, busy) {
  return async (event) => {
    event.preventDefault();
    const pressed = event.submitter ?? event.currentTarget;
    const text = pressed.textContent;
    problem.textContent = "";
    pressed.disabled = true;
    if (busy) pressed.textContent = busy;
    try {
      await action();
    } catch (error) {
      problem.textContent = error.message;
    }
    pressed.textContent = text;
    pressed.disabled = false;
  };
}

/** Places in the order things happened, without repeats in a row. */
const orderOf = (timeline) => timeline
  .filter((line) => !line.known && !["animal", "offline", "marker"].includes(line.kind) && line.place)
  .map((line) => line.place)
  .filter((place, index, all) => place !== all[index - 1]);

/** What to say when a copy for the police is ready. */
export const copiedTo = (select) =>
  select.value === "download" ? "Ready. It is in your browser's downloads." : select.value.startsWith("/dev/") ? "Copied. You can take the USB stick out." : `Copied to ${select.value.split("/").slice(3).join(" > ")}.`;

/** Where the copy goes. A page of the TrueNAS can only hand it to the browser. */
export const copyPlace = (drive) => (drive.value === "download"
  ? make("p", { className: "hint", textContent: "Your browser downloads it to the device you are using now." })
  : make("label", {}, "Copy to", drive));

export async function download(kind, id, names) {
  const answer = await fetch(`/police/${kind}-${id}${names ? "-names" : ""}.zip`);
  if (!answer.ok) throw new Error((await answer.json().catch(() => ({}))).error ?? "That did not work. Try again in a minute");
  const address = URL.createObjectURL(await answer.blob());
  make("a", { href: address, download: `Secure-Home ${kind} ${id}.zip` }).click();
  setTimeout(() => URL.revokeObjectURL(address), 60000);
}

/** What all sensors noticed together, as headings with a text. */
export const profileList = (rows) => make("dl", { className: "facts-list" }, ...rows.flatMap(({ what, text }) =>
  [make("dt", { textContent: what }), make("dd", { textContent: text })]));

/** What a new case about this visit starts with. The owner can change all of it. */
export const caseFrom = (one) => ({
  ...one.start_case,
  name: one.name || (one.start_case.plate ? `Vehicle ${one.start_case.plate}` : `Visit on ${day(one.start)}`),
  incidents: [one.id],
});

export function mount(root, { startCase, openCase }) {
  let page = null; // the list, as the server last gave it
  let chosen = null; // the incident that is open
  let shown = ""; // what is on the screen, to avoid drawing over a playing clip
  let all = false;
  let editing = false;
  let copiedNote = ""; // stays when the page is drawn again

  async function refresh() {
    if (editing) return;
    const wanted = chosen;
    const answer = await ask("");
    const incident = wanted && (await ask(`/${wanted}`).catch(() => null));
    // Something else was opened while waiting. A late answer must not replace it.
    if (editing || wanted !== chosen) return;
    page = answer;
    if (!incident) chosen = null;
    const now = JSON.stringify([page, incident, all]);
    const typing = root.contains(document.activeElement) && document.activeElement.matches("input, textarea, select");
    if (now === shown || typing || root.querySelector("video")) return;
    shown = now;
    root.replaceChildren(...(incident ? drawIncident(incident) : drawList()));
  }

  function go(id) {
    if (id !== chosen) copiedNote = "";
    chosen = id;
    editing = false;
    shown = "";
    root.replaceChildren();
    root.scrollTop = 0;
    return refresh();
  }

  function drawList() {
    const listed = page.incidents.filter((one) => all || one.saved || one.level !== "low");
    const hidden = page.incidents.length - listed.length;
    const rows = listed.map((one) => make("li", {}, make("button", { type: "button", className: "incident", onclick: () => go(one.id) },
      make("span", { className: `level ${one.level}` }, make("b", { textContent: one.score }), scoreLine(one).split(",")[0]),
      make("span", { className: "what" },
        make("strong", { textContent: one.name || [one.title, one.places.slice(0, 2).join(" and ")].filter(Boolean).join(" at ") }),
        make("small", { textContent: one.reasons.map((reason) => reason.text).join(", ") })),
      make("span", { className: "when" }, day(one.start), make("small", { textContent: `${clockTime(one.start)}${one.saved ? ", kept" : ""}` })))));
    const toggle = make("label", { className: "check" }, make("input", {
      type: "checkbox", checked: all, onchange: (event) => { all = event.target.checked; shown = ""; event.target.blur(); refresh(); },
    }), `Show low scores too${hidden ? ` (${hidden})` : ""}`);
    const problem = page.state === "starting" ? "Starting. This takes a minute." : FRIGATE[page.frigate];
    const clock = page.frigate_clock;
    return [
      make("div", { className: "heading" }, make("h1", { textContent: "Incidents" }), toggle,
        button("Settings", () => { editing = true; root.replaceChildren(...drawSettings()); }, { className: "quiet" })),
      problem ? make("p", { className: "error", textContent: problem }) : "",
      clock ? make("p", { className: "error", textContent: `The clock on Frigate's computer is about ${Math.round(Math.abs(clock) / 60)} minutes ${clock > 0 ? "ahead" : "behind"}. Set it right, or visits will be joined wrongly.` }) : "",
      rows.length ? make("ol", { className: "incidents" }, ...rows)
        : make("p", { className: "hint", textContent: "Nothing to check. Visits show up here when a camera or sensor notices something." }),
      make("p", { className: "hint", textContent: `Incidents are deleted after ${page.kept_days} ${page.kept_days === 1 ? "day" : "days"} unless you keep them.` }),
      rulesTable(),
    ];
  }

  function rulesTable() {
    const { check, high } = page.levels;
    return make("details", {}, make("summary", { textContent: "How the score works" }),
      make("p", { textContent: `Points are added for what happened, where and when. ${check} or more means check the cameras, and ${high} or more is high. The score rates the situation, never a person.` }),
      make("table", {}, make("tbody", {}, ...page.rules.map((rule) => make("tr", {},
        make("td", { textContent: rule.text }), make("td", { textContent: `${rule.points > 0 ? "+" : ""}${rule.points}` }))))));
  }

  function drawIncident(one) {
    const back = button("All incidents", () => go(null), { className: "quiet" });
    const sameDay = day(one.start) === day(one.end);
    const lines = one.timeline.map(drawLine);
    const order = orderOf(one.timeline);
    const onMap = page.places.some((place) => place.x !== null && order.includes(place.name));
    const seenProblem = make("p", { className: "error" });
    return [
      make("div", { className: "heading" }, back,
        make("h1", { textContent: one.name || [one.title, one.places.slice(0, 2).join(" and ")].filter(Boolean).join(" at ") })),
      make("p", { className: "hint", textContent: `${day(one.start)}, ${clockTime(one.start)} to ${sameDay ? "" : `${day(one.end)}, `}${clockTime(one.end)}` }),
      caseFile(one),
      make("div", { className: "columns" },
        make("div", { className: "wide" }, make("h2", { textContent: "Timeline" }), make("ol", { className: "timeline" }, ...lines)),
        make("div", { className: "side" },
          make("section", {}, make("h2", { textContent: "Score" }),
            make("p", { className: `level ${one.level}` }, make("b", { textContent: one.score }), `of 100, ${scoreLine(one).split(",")[0].toLowerCase()}`),
            make("table", {}, make("tbody", {}, ...one.reasons.map((reason) => make("tr", {},
              make("td", { textContent: reason.text }), make("td", { textContent: `${reason.points > 0 ? "+" : ""}${reason.points}` })))))),
          onMap ? make("section", {}, make("h2", { textContent: "Where" }), sketch(page.places, order),
            make("p", { className: "hint", textContent: "The numbers show the order in which places noticed something. It may not be the same person or vehicle." })) : "",
          keepSection(one),
          make("p", { className: "actions" }, button("Mark as seen", doing(seenProblem, async () => { await ask("/seen", { id: one.id }); await go(null); }), { className: "quiet" })),
          seenProblem)),
    ];
  }

  function caseFile(one) {
    const pictures = one.pictures.map(({ picture, text }) => {
      const shown = make("figure", {}, make("img", { src: picture, alt: text }), make("figcaption", { textContent: text }));
      shown.firstChild.addEventListener("error", () => shown.remove());
      return shown;
    });
    return make("section", { className: "case-file" }, make("h2", { textContent: "Case file for this visit" }),
      pictures.length ? make("div", { className: "pictures" }, ...pictures) : "",
      profileList(one.profile),
      make("p", { className: "hint", textContent: "Put together from everything noticed around the same time. That doesn't prove it belongs together." }),
      make("p", { className: "actions" },
        ...one.cases.map((file) => button(`Open the case ${file.name}`, () => openCase(file.id), { className: "quiet" })),
        one.cases.length ? "" : button("Start a case with this", () => startCase(caseFrom(one)), { className: "quiet" })));
  }

  function drawLine(line) {
    const media = make("div", { className: "evidence" });
    if (line.picture) {
      const picture = make("img", { src: line.picture, alt: "", loading: "lazy" });
      picture.addEventListener("error", () => picture.remove());
      media.append(picture);
    }
    if (line.video) {
      const play = button("Play the clip", () => {
        const video = make("video", { src: line.video, controls: true, autoplay: true });
        const close = button("Close the clip", () => { video.remove(); close.replaceWith(play); }, { className: "quiet" });
        video.addEventListener("error", () => video.replaceWith(make("p", { className: "hint", textContent: "The clip could not be played. It may have been deleted." })));
        play.replaceWith(video, close);
      }, { className: "quiet" });
      media.append(play);
    }
    const unknown = !line.known && ["person", "vehicle", "device", "radio"].includes(line.kind);
    const corrected = line.reported_start !== null
      ? `${line.correction ?? ""} It first said ${exact(line.reported_start)}.` : line.correction;
    return make("li", {},
      make("time", { textContent: exact(line.start) }),
      make("div", {},
        make("strong", { className: unknown ? "unfamiliar" : "", textContent: line.text }),
        line.plate ? plate(line.plate) : "",
        line.distance && line.kind === "device" ? make("div", { className: unknown ? "unknown" : "" }, distanceMark(line.distance)) : "",
        make("small", { textContent: [line.place, SOURCES[line.source], line.end === null ? "still going on" : ""].filter(Boolean).join(", ") }),
        ...line.notes.map((note) => make("small", { textContent: note })),
        corrected ? make("small", { textContent: corrected }) : "",
        media.childElementCount ? media : ""));
  }

  function keepSection(one) {
    const problem = make("p", { className: "error" });
    const name = make("input", { name: "name", maxLength: 80, value: one.name, autocomplete: "off" });
    const note = make("textarea", { name: "note", maxLength: 2000, rows: 3, value: one.note });
    const save = make("form", {},
      make("label", {}, "Name or report number", name),
      make("label", {}, "Your note, included in the police copy", note),
      make("button", { textContent: one.saved ? "Save changes" : "Keep this incident" }), problem);
    save.addEventListener("submit", doing(problem, async () => {
      await ask("/save", { id: one.id, name: name.value, note: note.value });
      document.activeElement?.blur();
      await go(one.id);
    }));
    if (!one.saved) {
      return make("section", {}, make("h2", { textContent: "Keep it" }),
        make("p", { textContent: "Copies the clips and pictures here, so they are not deleted. After that you can copy everything for the police." }), save);
    }

    const { copied, waiting, missing, bytes } = one.files;
    const count = [
      `${copied} ${copied === 1 ? "file" : "files"} kept, ${size(bytes)}`,
      waiting && `${waiting} still being copied`,
      missing && `${missing} could not be copied`,
    ].filter(Boolean).join(", ");
    const copyProblem = make("p", { className: "error" });
    const done = make("p", { role: "status", textContent: copiedNote });
    const drive = make("select", { name: "drive" }, ...one.drives.map((d) => make("option", { value: d.id, textContent: d.name })));
    const names = make("input", { type: "checkbox", name: "names" });
    const copy = make("form", {},
      copyPlace(drive),
      make("label", { className: "check" }, names, "Include names of workers and known vehicles"),
      make("button", { textContent: "Copy for the police" }), copyProblem, done);
    copy.addEventListener("submit", doing(copyProblem, async () => {
      done.textContent = copiedNote = "";
      if (drive.value === "download") await download("incident", one.id, names.checked);
      else await ask("/copy", { id: one.id, drive: drive.value, names: names.checked });
      done.textContent = copiedNote = copiedTo(drive);
    }, "Copying"));
    const release = make("p", { className: "actions" });
    const ask_first = button("Stop keeping it", () => release.replaceChildren(
      make("span", { textContent: `Delete the kept files? The incident itself goes after ${page.kept_days} days.` }),
      button("Yes, delete them", doing(problem, async () => { await ask("/release", { id: one.id }); await go(one.id); })),
      button("No", () => release.replaceChildren(ask_first), { className: "quiet" })), { className: "quiet" });
    release.append(ask_first);
    return make("section", {}, make("h2", { textContent: "Kept" }), make("p", { textContent: `${count}.` }), save,
      make("h3", { textContent: "Police copy" }),
      make("p", { className: "hint", textContent: "One file with a report, the timeline, and the original clips and pictures with their times." }),
      one.drives.length ? copy : make("p", { textContent: "Plug in a USB stick to copy it. It cannot be the stick this computer runs from." }),
      release);
  }

  function drawSettings() {
    const problem = make("p", { className: "error" });
    const places = page.places.map((place) => ({ ...place }));
    let placing = null;
    const days = make("input", { type: "number", min: 1, max: 90, value: page.keep_days, required: true });
    const cameras = page.cameras.map((camera) => ({
      camera: camera.camera,
      place: make("input", { value: camera.place, maxLength: 40, required: true, autocomplete: "off", ariaLabel: `Where ${camera.camera} is` }),
      ignore: make("input", { type: "checkbox", checked: camera.ignore, ariaLabel: `Leave out ${camera.camera}` }),
    }));
    const map = make("div");
    const hint = make("p", { className: "hint", role: "status" });
    const drawMap = () => {
      hint.textContent = placing ? `Tap the sketch where ${placing.name} is.` : "Choose Place on map beside a place, then tap where it is. A rough sketch is fine.";
      const svg = sketch(places);
      svg.addEventListener("click", (event) => {
        if (!placing) return;
        const box = svg.getBoundingClientRect();
        placing.x = Math.round(1000 * (event.clientX - box.left) / box.width) / 10;
        placing.y = Math.round(1000 * (event.clientY - box.top) / box.height) / 10;
        placing = null;
        drawMap();
      });
      map.replaceChildren(svg);
    };
    drawMap();
    const close = () => go(chosen);
    const form = make("form", {},
      cameras.length ? make("div", {}, make("h2", { textContent: "Cameras" }),
        make("table", {},
          make("thead", {}, make("tr", {}, ...["Camera", "Where it is", "Leave out"].map((text) => make("th", { scope: "col", textContent: text })))),
          make("tbody", {}, ...cameras.map((c) => make("tr", {}, make("td", { textContent: c.camera }), make("td", {}, c.place), make("td", {}, c.ignore))))),
        make("p", { className: "hint", textContent: "Leave out any camera that faces a public road or a neighbor. Give two cameras the same place name if they watch the same spot." })) : "",
      make("h2", { textContent: "Places" }),
      make("table", {},
        make("thead", {}, make("tr", {}, ...["Place", "Valuables kept here", ""].map((text) => make("th", { scope: "col", textContent: text })))),
        make("tbody", {}, ...places.map((place) => make("tr", {},
          make("td", { textContent: place.name }),
          make("td", {}, make("input", { type: "checkbox", checked: place.guarded, ariaLabel: `Valuables are kept at ${place.name}`, onchange: (event) => { place.guarded = event.target.checked; } })),
          make("td", {}, button("Place on map", () => { placing = place; drawMap(); map.scrollIntoView({ block: "center" }); }, { className: "quiet" })))))),
      places.length ? "" : make("p", { className: "hint", textContent: "Places appear here once a camera or sensor has noticed something." }),
      map, hint,
      make("label", {}, "Delete unsaved incidents after", make("span", { className: "unit" }, days, " days")),
      make("p", { className: "hint", textContent: "The Wi-Fi and Bluetooth logs have their own limits. The shortest one counts." }),
      make("p", { className: "actions" }, make("button", { textContent: "Save" }), button("Cancel", close, { className: "quiet" })), problem);
    form.addEventListener("submit", doing(problem, async () => {
      // A camera that moves to a new name takes the old place's setting with it.
      const renamed = cameras.flatMap((c) => {
        const before = page.cameras.find((one) => one.camera === c.camera).place;
        const name = c.place.value.trim();
        const old = places.find((place) => place.name === before);
        return name !== before && old && !places.some((place) => place.name === name) ? [{ ...old, name }] : [];
      });
      await ask("/settings", {
        keep_days: days.valueAsNumber,
        cameras: cameras.map((c) => ({ camera: c.camera, place: c.place.value, ignore: c.ignore.checked })),
        places: [...places, ...renamed],
      });
      document.activeElement?.blur();
      await close();
    }));
    const signIn = signInForm();
    return [make("div", { className: "heading" }, make("h1", { textContent: "Incident settings" })),
      make("div", { className: "columns" }, make("section", { className: "wide" }, form), signIn)];
  }

  function signInForm() {
    if (!["needs sign-in", "sign-in refused"].includes(page.frigate)) return "";
    const problem = make("p", { className: "error" });
    const user = make("input", { required: true, autocomplete: "off" });
    const password = make("input", { type: "password", required: true, autocomplete: "off" });
    const form = make("form", {}, make("label", {}, "User name", user), make("label", {}, "Password", password),
      make("button", { textContent: "Sign in" }), problem);
    form.addEventListener("submit", doing(problem, async () => {
      await ask("/sign-in", { user: user.value, password: password.value });
      document.activeElement?.blur();
      await go(chosen);
    }));
    return make("section", {}, make("h2", { textContent: "Frigate account" }),
      make("p", { textContent: "In Frigate's settings, make a user with the viewer role for this computer. It only needs to look." }), form);
  }

  return { refresh, show: go };
}
