// The Cases page: vehicles that came back, the owner's case files, and when and where it happens.
// The owner decides what belongs to a case. Only license plates are matched automatically.
import { between, hourName, panel, plural, say } from "./charts.js";
import { button, caseFrom, copiedTo, copyPlace, download, day, doing, profileList } from "./incidents.js";
import { capital, clockTime, make, plate, readable } from "./watch.js";

const KINDS = { vehicle: "Vehicle", person: "Unknown person", other: "Other" };
const DAY = 24 * 3600;
const MAX_PLACES = 5;
const MAX_DAYS = 31;

async function ask(path, body) {
  const response = await fetch(`/api/cases${path}`, body && {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  return answer;
}

const when = (seconds) => `${day(seconds)}, ${clockTime(seconds)}`;
const heading = (one) => one.name || [one.title, one.places.slice(0, 2).join(" and ")].filter(Boolean).join(" at ");
const localDay = (seconds) => {
  const date = new Date(seconds * 1000);
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map((part) => String(part).padStart(2, "0")).join("-");
};

export function picture(address, words = "No picture") {
  const media = make("span", { className: "media" }, make("span", { textContent: words }));
  if (address) {
    const image = make("img", { src: address, alt: "", loading: "lazy" });
    image.addEventListener("error", () => image.replaceWith(make("span", { textContent: words })));
    media.replaceChildren(image);
  }
  return media;
}

// Patterns. These are about incidents, never about who somebody is.

function columns(counts, label, words) {
  const highest = Math.max(1, ...counts);
  return make("div", { className: "columns-chart", role: "img", ariaLabel: label }, ...counts.map((count, index) => {
    const bar = make("i");
    bar.style.height = `${(100 * count) / highest}%`;
    return say(make("span", {}, count ? bar : null), `${words(index)}: ${count || "none"}`);
  }));
}

export function patterns(starts) {
  const hours = new Array(24).fill(0);
  const days = new Array(7).fill(0);
  const places = new Map();
  for (const { start, entry } of starts) {
    const date = new Date(start * 1000);
    hours[(date.getHours() + 12) % 24] += 1;
    // After midnight still belongs to the night that began the evening before.
    days[new Date((start - DAY / 2) * 1000).getDay()] += 1;
    if (entry) places.set(entry, (places.get(entry) ?? 0) + 1);
  }
  const name = (index, weekday) => new Date(2023, 0, 1 + index).toLocaleDateString([], { weekday });
  const top = (counts) => counts.indexOf(Math.max(...counts));
  const ranked = [...places].sort((a, b) => b[1] - a[1]).slice(0, MAX_PLACES);
  const hourText = `Most often from ${between((top(hours) + 12) % 24)}.`;
  const dayText = `Most often the night of ${name(top(days), "long")}.`;
  const placeText = ranked.length ? `Most often at ${ranked[0][0]}.` : "No place is known yet.";
  return make("div", { className: "trio" },
    panel("What time", hourText, columns(hours, hourText, (index) => between((index + 12) % 24)),
      make("div", { className: "columns-axis" }, ...hours.map((_, index) =>
        make("span", { textContent: index % 6 === 0 ? hourName((index + 12) % 24) : "" })))),
    panel("Which night", dayText, columns(days, dayText, (index) => `Night of ${name(index, "long")}`),
      make("div", { className: "columns-axis days" }, ...days.map((_, index) => make("span", { textContent: name(index, "short") })))),
    panel("Where it starts", placeText, make("div", { className: "bars" }, ...ranked.flatMap(([place, count]) => {
      const bar = make("i");
      bar.style.width = `${(100 * count) / ranked[0][1]}%`;
      return [make("span", { textContent: place }), make("span", {}, bar), make("b", { textContent: count })];
    }))));
}

/** One square for each day, filled on the days something was seen. */
function daysSeen(times, days) {
  const today = new Date();
  today.setHours(12, 0, 0, 0);
  const seen = new Set(times.map(localDay));
  const listed = Array.from({ length: days }, (_, index) => {
    const date = new Date(today);
    date.setDate(date.getDate() - (days - 1 - index));
    return localDay(date.getTime() / 1000);
  });
  const count = listed.filter((date) => seen.has(date)).length;
  return make("span", { className: "visits", role: "img", ariaLabel: `Seen on ${plural(count, "day")} of the past ${days}` },
    ...listed.map((date) => make("i", { className: seen.has(date) ? "came" : "" })));
}

export function mount(root, { openIncident, openPlate }) {
  let page = null;
  let chosen = null; // the case that is open
  let form = null; // the entries of a form that is being filled in, or null
  let shown = "";

  async function refresh() {
    if (form) return;
    const answer = await ask("");
    if (form) return; // opened while waiting
    page = answer;
    const now = JSON.stringify([page, chosen]);
    const typing = root.contains(document.activeElement) && document.activeElement.matches("input, textarea, select");
    if (now === shown || typing) return;
    shown = now;
    const one = page.cases.find(({ id }) => id === chosen);
    if (!one) chosen = null;
    root.replaceChildren(...(one ? drawCase(one) : drawList()));
  }

  function go(id = null) {
    chosen = id;
    form = null;
    shown = "";
    root.scrollTop = 0;
    return refresh();
  }

  function edit(values) {
    form = values;
    root.scrollTop = 0;
    root.replaceChildren(...drawForm(values));
    root.querySelector("form input")?.focus();
  }

  function drawList() {
    const span = Math.min(page.kept_days + 1, MAX_DAYS); // the oldest day is a part of one
    const repeats = page.repeats.map((one) => make("article", { className: "panel file" }, picture(one.picture),
      make("div", { className: "about" },
        make("div", {}, plate(one.plate)),
        make("strong", { textContent: `Came ${one.visits.length} times` }),
        make("span", { className: "facts", textContent: [capital(readable(one.looks)), one.trailer && "with a trailer"].filter(Boolean).join(", ") || "Color and model not known" }),
        make("span", { className: "facts", textContent: `Last on ${when(one.visits.at(-1))}, at ${one.places.join(" and ")}` }),
        daysSeen(one.visits, span),
        make("small", { textContent: `Past ${plural(span, "day")}, with today on the right` }),
        button("Everything about this plate", () => openPlate(one.plate), { className: "quiet" }),
        one.case ? button("Open its case", () => go(one.case), { className: "quiet" })
          : button("Start a case", () => edit({ kind: "vehicle", name: `Vehicle ${one.plate}`, plate: one.plate, look: capital(readable(one.looks)), incidents: one.incidents })))));
    const visits = page.visits.map((one) => {
      const problem = make("p", { className: "error", role: "status" });
      return make("article", { className: "panel file" }, picture(one.picture),
        make("div", { className: "about" },
          make("strong", { textContent: heading(one) }),
          make("span", { className: "facts", textContent: when(one.start) }),
          profileList(one.profile),
          make("small", { textContent: one.saved ? "Kept" : `Deleted after ${plural(page.kept_days, "day")} unless you keep it or start a case` }),
          button("Pictures and timeline", () => openIncident(one.id), { className: "quiet" }),
          ...one.matches.map((match) => make("div", {},
            make("p", { className: "unfamiliar", textContent: `Plate ${match.plate} is also in the case ${match.name}. Compare the pictures first.` }),
            button("Yes, add it to that case", doing(problem, async () => { await ask("/link", { id: match.id, incident: one.id }); await go(match.id); })))),
          one.matches.length ? "" : button("Start a case with this", () => edit(caseFrom(one)), { className: "quiet" }), problem));
    });
    const cases = page.cases.map((one) => {
      const [last] = one.incidents;
      const card = make("button", { type: "button", className: `panel file${one.review_due ? " due" : ""}` },
        picture(one.incidents.find((incident) => incident.picture)?.picture),
        make("span", { className: "about" },
          make("span", {}, make("span", { className: "tag", textContent: one.closed ? "Closed" : KINDS[one.kind] })),
          make("strong", { textContent: one.name }),
          make("span", { className: "facts", textContent: last
            ? `${plural(one.incidents.length, "incident")}, last on ${when(last.start)}` : "No incidents added yet" }),
          one.review_due ? make("span", { className: "unfamiliar", textContent: "Time to review this case" }) : ""));
      card.addEventListener("click", () => go(one.id));
      return card;
    });
    return [
      make("div", { className: "heading" }, make("h1", { textContent: "Cases" }),
        button("Start a case", () => edit({ kind: "person", incidents: [] }))),
      page.recent.length >= 3 ? patterns(page.recent)
        : make("p", { className: "hint", textContent: "Charts of when and where it happens appear after 3 incidents." }),
      make("h2", { textContent: "Newest visits" }),
      visits.length ? make("div", { className: "files" }, ...visits)
        : make("p", { className: "hint", textContent: "None right now. Each visit worth checking gets its own case file here, with everything the cameras, plate reader, face recognition, Wi-Fi and Bluetooth noticed." }),
      make("h2", { textContent: "Unfamiliar vehicles that came back" }),
      repeats.length ? make("div", { className: "files" }, ...repeats)
        : make("p", { className: "hint", textContent: page.reads_plates
          ? `None in the past ${plural(page.kept_days, "day")}. A vehicle shows up here when its plate is read on two visits.`
          : page.drives[0]?.id === "download"
            ? "Plates are not read yet while the TrueNAS runs the cameras. You can still start a case yourself."
            : "This computer doesn't read plates itself. A TrueNAS can do it: see Plates and faces on the System page. You can still start a case yourself." }),
      make("h2", { textContent: "Your case files" }),
      cases.length ? make("div", { className: "files" }, ...cases)
        : make("p", { className: "hint", textContent: "Start a case to keep pictures, times, losses and the police number for one vehicle or person together." }),
      make("p", { className: "hint", textContent: "You decide which incidents belong together. Only people who agreed to it are recognized by face or phone. The faces and phones of strangers are never matched between visits, because a wrong match could point at an innocent visitor." }),
    ];
  }

  function drawCase(one) {
    const problem = make("p", { className: "error", role: "status" });
    const act = (path, body, after = () => go(one.id)) => doing(problem, async () => { await ask(path, { id: one.id, ...body }); await after(); });
    const cover = one.incidents.find((incident) => incident.picture);
    const facts = Object.entries({
      Plate: one.plate && plate(one.plate),
      Description: one.look,
      Losses: one.losses,
      "Police case": one.police,
      Notes: one.note,
      Incidents: one.incidents.length ? `${one.incidents.length}, from ${day(one.incidents.at(-1).start)} to ${day(one.incidents[0].start)}` : "None yet",
      "Review on": day(one.review),
    }).filter(([, value]) => value).flatMap(([name, value]) => [make("dt", { textContent: name }), make("dd", {}, value)]);
    const linked = new Set(one.incidents.map(({ id }) => id));
    const same = page.recent.filter(({ id }) => one.suggested[id]);
    const others = page.recent.filter(({ id }) => !linked.has(id));
    const choice = make("select", { ariaLabel: "Incident to add" }, ...others.map((other) =>
      make("option", { value: other.id, textContent: `${when(other.start)}: ${heading(other)}` })));
    const remove = make("span", { className: "actions" });
    const askFirst = button("Delete case", () => remove.replaceChildren(
      make("span", { textContent: "Delete the case and what you wrote? Its incidents go too, unless you kept them yourself." }),
      button("Yes, delete it", act("/delete", {}, () => go())),
      button("No", () => remove.replaceChildren(askFirst), { className: "quiet" })), { className: "quiet" });
    remove.append(askFirst);
    return [
      make("div", { className: "heading" }, button("All cases", () => go(), { className: "quiet" }), make("h1", { textContent: one.name }),
        button("Edit", () => edit({ ...one }), { className: "quiet" })),
      one.review_due ? make("p", { className: "actions" }, make("span", { className: "unfamiliar", textContent: "Do you still need this case?" }),
        button("Keep it 90 more days", act("/review", {}), { className: "quiet" }),
        button("Close it", act("/close", { closed: true }), { className: "quiet" })) : "",
      make("section", { className: "panel profile" }, picture(cover?.picture, "Add an incident with a picture"),
        make("div", { className: "about" }, make("span", { className: "tag", textContent: one.closed ? `Closed on ${day(one.closed)}` : KINDS[one.kind] }),
          make("dl", {}, ...facts),
          one.plate ? button("Everything about this plate", () => openPlate(one.plate), { className: "quiet" }) : "",
          one.plate && !one.closed ? make("p", { className: "hint", textContent: "You get an urgent alert if a camera reads this plate again." }) : "")),
      one.incidents.length >= 3 ? make("div", { style: "margin-top: 14px" }, patterns(one.incidents)) : "",
      make("div", { className: "columns" },
        make("section", { className: "panel wide" }, make("h2", { textContent: "What belongs to this case" }),
          make("p", { className: "hint", textContent: "Put together by you. The system hasn't confirmed that it was the same person or vehicle." }),
          make("ol", { className: "linked" }, ...one.incidents.map((incident) => make("li", {},
            incident.picture ? make("img", { src: incident.picture, alt: "", loading: "lazy" }) : "",
            make("div", {}, make("strong", { textContent: heading(incident) }), make("small", { textContent: when(incident.start) }),
              make("details", {}, make("summary", { textContent: "What was noticed" }), profileList(incident.profile))),
            button("Timeline", () => openIncident(incident.id), { className: "quiet" }),
            button("Take out", act("/unlink", { incident: incident.id }), { className: "quiet" })))),
          same.length ? make("h3", { textContent: "Does this belong here too?" }) : "",
          same.length ? make("ol", { className: "linked" }, ...same.map((other) => make("li", {},
            other.picture ? make("img", { src: other.picture, alt: "", loading: "lazy" }) : "",
            make("div", {}, make("strong", { textContent: heading(other) }),
              make("small", { textContent: `${when(other.start)}. Plate ${one.suggested[other.id]} was read. Compare the pictures first.` })),
            button("Timeline", () => openIncident(other.id), { className: "quiet" }),
            button("Yes, add it", act("/link", { incident: other.id }), { className: "quiet" })))) : "",
          others.length ? make("p", { className: "actions" }, choice,
            button("Add incident", (event) => act("/link", { incident: Number(choice.value) })(event), { className: "quiet" })) : ""),
        make("section", { className: "panel" }, make("h2", { textContent: "For the police" }), policeCopy(one),
          make("p", { className: "actions" },
            button(one.closed ? "Open it again" : "Close case", act("/close", { closed: !one.closed }), { className: "quiet" }), remove), problem)),
    ];
  }

  function policeCopy(one) {
    if (!page.drives.length) return make("p", { textContent: "Plug in a USB stick to copy the whole case, with its clips and pictures." });
    const problem = make("p", { className: "error" });
    const done = make("p", { role: "status" });
    const drive = make("select", {}, ...page.drives.map((stick) => make("option", { value: stick.id, textContent: stick.name })));
    const names = make("input", { type: "checkbox" });
    const copy = make("form", {}, copyPlace(drive),
      make("label", { className: "check" }, names, "Include names of workers and known vehicles"),
      make("button", { textContent: "Copy the case" }), problem, done);
    copy.addEventListener("submit", doing(problem, async () => {
      done.textContent = "";
      if (drive.value === "download") await download("case", one.id, names.checked);
      else await ask("/copy", { id: one.id, drive: drive.value, names: names.checked });
      done.textContent = copiedTo(drive);
    }, "Copying"));
    return copy;
  }

  function drawForm(values) {
    const isNew = !values.id;
    const problem = make("p", { className: "error" });
    const kind = make("select", {}, ...Object.entries(KINDS).map(([value, text]) => make("option", { value, textContent: text, selected: value === values.kind })));
    const field = (key, maxLength, rows) => make(rows ? "textarea" : "input", { name: key, maxLength, value: values[key] ?? "", autocomplete: "off", ...(rows ? { rows } : {}) });
    const entries = {
      name: field("name", 80), plate: field("plate", 15), look: field("look", 500, 3), losses: field("losses", 500, 2),
      police: field("police", 80), note: field("note", 2000, 4),
    };
    entries.name.required = true;
    const review = make("input", { type: "date", value: localDay(values.review ?? Date.now() / 1000 + 90 * DAY), required: true });
    const box = make("form", {},
      isNew ? make("label", {}, "About", kind) : "",
      make("label", {}, "Short name", entries.name),
      make("label", {}, "License plate, if you know it", entries.plate),
      make("label", {}, "What you saw", entries.look),
      make("p", { className: "hint", textContent: "Clothing, what they carried, vehicle marks and what they did." }),
      make("label", {}, "What was taken or damaged", entries.losses),
      make("label", {}, "Police case number", entries.police),
      make("label", {}, "Your notes", entries.note),
      isNew ? "" : make("label", {}, "Review this case on", review),
      make("p", { className: "actions" }, make("button", { textContent: isNew ? "Start the case" : "Save" }),
        button("Cancel", () => go(values.id ?? null), { className: "quiet" })), problem);
    box.addEventListener("submit", doing(problem, async () => {
      const body = Object.fromEntries(Object.entries(entries).map(([key, input]) => [key, input.value]));
      await ask(isNew ? "/open" : "/save", isNew ? { ...body, kind: kind.value, incidents: values.incidents } : { ...body, id: values.id, review: review.value });
      document.activeElement?.blur();
      await go(values.id ?? null);
    }));
    return [make("div", { className: "heading" }, make("h1", { textContent: isNew ? "Start a case" : "Edit case" })), make("section", { className: "panel" }, box)];
  }

  return { refresh, show: go, start: edit };
}
