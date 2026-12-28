// The Vehicles page: a page for each license plate, and the list of every vehicle.
// A plate can be misread, so only the owner joins or corrects plates. Nothing is looked up.
import { panel, plural } from "./charts.js";
import { patterns, picture } from "./cases.js";
import { button, day, doing } from "./incidents.js";
import { capital, clockTime, drawVehicles, make, plate, readable } from "./watch.js";

const SHOWN_FIRST = 20;
const MANY = 24;
const SURE = 0.9; // below this, the reading is worth checking

async function ask(path, body) {
  const response = await fetch(`/api/plates${path}`, body && {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  return answer;
}

const when = (seconds) => `${day(seconds)}, ${clockTime(seconds)}`;
const looksOf = ({ color, make: brand, model, type, trailer }) => capital([
  [color, brand, model].filter(Boolean).map(readable).join(" "),
  type && readable(type),
  ["livestock", "other"].includes(trailer) && "with a trailer",
].filter(Boolean).join(", "));
const plain = (text) => text.replace(/[^\p{L}\p{N}]/gu, "").toUpperCase();
const who = (one) => one.name || (one.known ? "Known" : "Unfamiliar");

function facts(entries) {
  return make("dl", {}, ...entries.filter(([, value]) => value)
    .flatMap(([name, value]) => [make("dt", { textContent: name }), make("dd", {}, value)]));
}

export function mount(root, { openIncident, openCase, startCase }) {
  let page = null;
  let log = []; // every vehicle, also those without a readable plate
  let chosen = null; // the plate that is open
  let editing = false;
  let shown = "";
  let everything = false; // whether the whole list is open
  let wanted = { text: "", show: "all" };
  let note = "";

  async function refresh(vehicles) {
    log = vehicles ?? log;
    if (editing) return;
    const open = chosen;
    const answer = await ask("");
    const one = open && (await ask(`/${open}`).catch(() => null));
    // Something else was opened while waiting. A late answer must not replace it.
    if (editing || open !== chosen) return;
    page = answer;
    const now = JSON.stringify([page, one, chosen ? null : log, everything, wanted, note]);
    const typing = root.contains(document.activeElement) && document.activeElement.matches("input, textarea, select");
    if (now === shown || typing || root.querySelector("video")) return;
    shown = now;
    root.replaceChildren(...(one ? drawPage(one) : chosen ? drawGone() : drawList()));
  }

  function go(text = null, told = "") {
    chosen = text;
    editing = false;
    everything = false;
    note = told;
    shown = "";
    document.activeElement?.blur();
    root.replaceChildren(); // a playing clip must not hold up the next page
    root.scrollTop = 0;
    return refresh();
  }

  /** Keep the page still while something is being entered. */
  function edit(children) {
    editing = true;
    root.replaceChildren(...children);
    root.scrollTop = 0;
    root.querySelector("form input")?.focus();
  }

  // The list

  function drawCard(one) {
    const card = make("button", { type: "button", className: "panel file" }, picture(one.picture),
      make("span", { className: "about" },
        make("span", {}, plate(one.plate)),
        make("strong", { className: one.known ? "" : "unfamiliar", textContent: who(one) }),
        make("span", { className: "facts", textContent: looksOf(one.looks) || "Color and model not known" }),
        make("span", { className: "facts", textContent: one.visits
          ? `${plural(one.visits, "visit")}, last on ${when(one.last)}` : "No visits saved" }),
        one.case ? make("span", {}, make("span", { className: "tag", textContent: "In a case" })) : ""));
    card.addEventListener("click", () => go(one.plate));
    return card;
  }

  function drawList() {
    const cards = make("div", { className: "files" });
    const none = make("p", { className: "hint", role: "status" });
    const search = make("input", { type: "search", value: wanted.text, placeholder: "Plate, name, color or model", ariaLabel: "Search plates", maxLength: 80 });
    const choice = make("select", { ariaLabel: "Which vehicles" }, ...[["all", "All plates"], ["unfamiliar", "Unfamiliar"], ["known", "Known"], ["often", "Came more than once"]]
      .map(([value, textContent]) => make("option", { value, textContent, selected: value === wanted.show })));
    const fill = () => {
      wanted = { text: search.value, show: choice.value };
      const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      const found = page.plates.filter((one) => {
        if (choice.value === "known" ? !one.known : choice.value === "unfamiliar" ? one.known : choice.value === "often" && one.visits < 2) return false;
        const text = [one.name, one.note, looksOf(one.looks)].join(" ").toLowerCase();
        return words.every((word) => text.includes(word)) || (plain(search.value) && one.plate.includes(plain(search.value)));
      });
      const few = everything ? found : found.slice(0, MANY);
      cards.replaceChildren(...few.map(drawCard));
      more.hidden = few.length === found.length;
      more.textContent = `Show all ${found.length}`;
      none.textContent = found.length ? "" : page.plates.length ? "No plate matches."
        : "No plate has been read yet. Plates can be read when a vehicle passes close to a camera.";
      none.hidden = Boolean(found.length);
    };
    const more = button("", () => { everything = true; fill(); }, { className: "quiet" });
    search.addEventListener("input", fill);
    choice.addEventListener("change", fill);
    fill();
    const vehicles = make("div");
    if (log.length) drawVehicles(vehicles, log, go);
    return [
      make("div", { className: "heading" }, make("h1", { textContent: "Vehicles" }), search, choice,
        button("Settings", drawSettings, { className: "quiet" })),
      note ? make("p", { role: "status", textContent: note }) : "",
      none, cards, make("p", { className: "actions" }, more),
      log.length ? vehicles : "",
      make("p", { className: "hint", textContent: `Only what your own cameras saw. Visits are deleted after ${plural(page.keep_days, "day")}, except in incidents you keep. Plates can be misread, so compare the pictures.` }),
    ];
  }

  function drawSettings() {
    const problem = make("p", { className: "error", role: "status" });
    const days = make("input", { type: "number", min: 1, max: 730, value: page.keep_days, required: true });
    const form = make("form", {},
      make("label", { className: "unit" }, "Delete visits after this many days", days),
      make("p", { className: "hint", textContent: "Names and notes stay until you delete them. Visits in an incident or case you keep stay as long as it does. A shorter time deletes older visits within minutes, and they can't be brought back." }),
      make("p", { className: "actions" }, make("button", { textContent: "Save" }), button("Cancel", () => go(), { className: "quiet" })), problem);
    form.addEventListener("submit", doing(problem, async () => {
      await ask("/settings", { keep_days: days.valueAsNumber });
      await go(null, "Saved.");
    }));
    edit([make("div", { className: "heading" }, make("h1", { textContent: "How long to keep visits" })), make("section", { className: "panel" }, form)]);
  }

  // One plate

  const back = () => button("All vehicles", () => go(), { className: "quiet" });

  function drawGone() {
    return [make("div", { className: "heading" }, back(), make("h1", { textContent: chosen })),
      make("p", { className: "hint", textContent: "Nothing is saved about this plate anymore." })];
  }

  function drawPage(one) {
    const problem = make("p", { className: "error", role: "status" });
    const act = (path, body, after = () => go(one.plate)) => doing(problem, async () => { await ask(path, body); await after(); });
    const remove = make("span", { className: "actions" });
    const askFirst = button("Delete this page", () => remove.replaceChildren(
      make("span", { textContent: "Delete its visits, pictures, name and notes? Incidents and cases keep theirs." }),
      button("Yes, delete it", act("/delete", { plate: one.plate }, () => go(null, `The page of ${one.plate} was deleted.`))),
      button("No", () => remove.replaceChildren(askFirst), { className: "quiet" })), { className: "quiet" });
    remove.append(askFirst);
    const misread = Object.entries(one.readings).filter(([reading]) => reading !== one.plate);
    const watched = one.cases.find((item) => item.watched);
    return [
      make("div", { className: "heading" }, back(), make("h1", { textContent: one.name || one.plate }),
        button("Edit", () => drawForm(one), { className: "quiet" })),
      note ? make("p", { role: "status", textContent: note }) : "",
      ...one.alike.map((other) => drawAlike(one, other, act)),
      problem,
      make("section", { className: "panel profile" }, picture(one.picture),
        make("div", { className: "about" }, make("span", { className: one.known ? "tag" : "tag unfamiliar", textContent: one.known ? "Known" : "Unfamiliar" }),
          facts([
            ["Plate", plate(one.plate)],
            ["Looks", looksOf(one.looks) || "Not known"],
            ["Visits", one.visits ? `${one.visits}, from ${day(one.first)} to ${when(one.last)}` : "None saved"],
            ["Notes", one.note],
            ["Also read as", misread.map(([reading, times]) => `${reading} (${plural(times, "time")})`).join(", ")],
          ]),
          one.close ? make("img", { className: "closeup", src: one.close, alt: `Close-up of the plate read as ${one.plate}` }) : "",
          one.known ? make("p", { className: "hint", textContent: "Known vehicles don't start an incident." }) : "")),
      one.times.length >= 3 ? make("div", { style: "margin-top: 14px" },
        patterns(one.times.map((start) => ({ start, entry: one.sightings.find((seen) => Math.abs(seen.start - start) < 1)?.place })))) : "",
      make("div", { className: "columns" },
        make("section", { className: "panel wide" }, make("h2", { textContent: "Every time it was seen" }), drawSeen(one, act)),
        make("div", { className: "side" },
          panel("Incidents and cases", "",
            one.cases.length || one.incidents.length ? "" : make("p", { className: "hint", textContent: one.known ? "Known vehicles are left out of incidents." : "None saved." }),
            make("ol", { className: "linked" },
              ...one.cases.map((item) => make("li", {}, make("div", {}, make("strong", { textContent: item.name }), make("small", { textContent: item.closed ? "Closed case" : "Case" })),
                button("Open", () => openCase(item.id), { className: "quiet" }))),
              ...one.incidents.map((item) => make("li", {}, make("div", {}, make("strong", { textContent: item.name || [item.title, item.places[0]].filter(Boolean).join(" at ") }), make("small", { textContent: when(item.start) })),
                button("Timeline", () => openIncident(item.id), { className: "quiet" })))),
            watched || one.known ? "" : button("Start a case", () => startCase({
              kind: "vehicle", name: one.name || `Vehicle ${one.plate}`, plate: one.plate, look: looksOf(one.looks), incidents: one.incidents.map(({ id }) => id),
            }))),
          panel("Joined plates", "",
            make("p", { className: "hint", textContent: "If the camera misreads this plate, join the wrong reading here. Later readings with the same mistake then come to this page too." }),
            make("ol", { className: "linked" }, ...one.joined.map((reading) => make("li", {}, make("div", {}, plate(reading)),
              button("Separate", act("/separate", { reading }), { className: "quiet" })))),
            joinForm(one, problem)),
          make("p", { className: "actions" }, remove))),
    ];
  }

  /** The owner sees both pictures before two pages become one. */
  function drawAlike(one, other, act) {
    const side = (item) => make("div", {}, item.close || item.picture ? make("img", { src: item.close || item.picture, alt: "" }) : "",
      make("div", {}, plate(item.plate), make("small", { textContent: [plural(item.visits, "visit"), looksOf(item.looks)].filter(Boolean).join(", ") })));
    return make("section", { className: "panel alike" },
      make("div", {}, make("h2", { textContent: "Is this the same vehicle?" }),
        make("p", { className: "hint", textContent: "The plates differ by one character, or by ones that look alike." })),
      side(one), side(other),
      make("p", { className: "actions" },
        button(`Yes, both are ${one.plate}`, act("/join", { plate: other.plate, into: one.plate })),
        button(`Yes, both are ${other.plate}`, act("/join", { plate: one.plate, into: other.plate }, () => go(other.plate))),
        button("No, two vehicles", act("/apart", { plate: one.plate, other: other.plate }), { className: "quiet" })));
  }

  function joinForm(one, problem) {
    const reading = make("input", { ariaLabel: "Wrong reading", placeholder: "Wrong reading", maxLength: 15, required: true, autocomplete: "off" });
    const form = make("form", { className: "actions" }, reading, make("button", { className: "quiet", textContent: "Join" }));
    form.addEventListener("submit", doing(problem, async () => {
      await ask("/join", { plate: reading.value, into: one.plate });
      await go(one.plate);
    }));
    return form;
  }

  function drawSeen(one, act) {
    const line = (seen) => {
      const place = make("div");
      const actions = make("p", { className: "actions" });
      if (seen.video) {
        const play = button("Play", () => {
          const video = make("video", { src: seen.video, controls: true, autoplay: true });
          const close = button("Close the clip", () => { video.remove(); close.replaceWith(play); }, { className: "quiet" });
          video.addEventListener("error", () => video.replaceWith(make("p", { className: "hint", textContent: "The clip could not be played. It may have been deleted." })));
          place.append(video);
          play.replaceWith(close);
        }, { className: "quiet" });
        actions.append(play);
      }
      const wrong = button("Wrong plate", () => {
        const text = make("input", { ariaLabel: "The right plate", placeholder: "The right plate", maxLength: 15, required: true, autocomplete: "off" });
        const form = make("form", { className: "actions" }, text, make("button", { textContent: "Correct" }),
          button("Cancel", () => { form.replaceWith(wrong); }, { className: "quiet" }));
        form.addEventListener("submit", (event) => act("/correct", { event: seen.event, corrected: text.value }, () => go(plain(text.value), "The visit was moved to this page."))(event));
        wrong.replaceWith(form);
        text.focus();
      }, { className: "quiet" });
      actions.append(seen.corrected ? button("Undo the correction", act("/correct", { event: seen.event }, () => go(seen.reading)), { className: "quiet" }) : wrong);
      const read = seen.score ? `Read as ${seen.reading}, ${Math.round(seen.score * 100)}% sure` : `Read as ${seen.reading}`;
      return make("li", {}, picture(seen.close || seen.picture),
        make("div", {}, make("strong", { textContent: when(seen.start) }),
          make("small", { textContent: [seen.place, looksOf(seen.looks)].filter(Boolean).join(", ") }),
          make("small", { className: (seen.score ?? 1) < SURE ? "unfamiliar" : "", textContent: seen.corrected ? `${read}, corrected by you` : read }),
          seen.correction ? make("small", { textContent: seen.correction }) : "", actions, place));
    };
    const list = make("ol", { className: "linked seen" }, ...one.sightings.slice(0, everything ? undefined : SHOWN_FIRST).map(line));
    if (!one.sightings.length) return make("p", { className: "hint", textContent: `Visits are deleted after ${plural(one.keep_days, "day")}.` });
    if (everything || one.sightings.length <= SHOWN_FIRST) {
      return one.seen > one.sightings.length ? make("div", {}, list, make("p", { className: "hint", textContent: `The newest ${one.sightings.length} of ${one.seen}.` })) : list;
    }
    return make("div", {}, list, button(`Show all ${one.sightings.length}`, () => { everything = true; refresh(); }, { className: "quiet" }));
  }

  function drawForm(one) {
    const problem = make("p", { className: "error", role: "status" });
    const name = make("input", { maxLength: 80, value: one.name, autocomplete: "off" });
    const text = make("textarea", { maxLength: 2000, rows: 5, value: one.note });
    const known = make("input", { type: "checkbox", checked: one.known });
    const form = make("form", {},
      make("label", {}, "Name", name),
      make("p", { className: "hint", textContent: "For example a worker, a neighbor or a feed delivery." }),
      make("label", { className: "check" }, known, "I know this vehicle, so it should not start an incident"),
      make("p", { className: "hint", textContent: one.listed ? "This plate is also on the known list in Frigate's settings. Take it off there to make it unfamiliar." : "A copied plate would pass as this vehicle too, so check the pictures now and then." }),
      make("label", {}, "Your notes", text),
      make("p", { className: "actions" }, make("button", { textContent: "Save" }), button("Cancel", () => go(one.plate), { className: "quiet" })), problem);
    form.addEventListener("submit", doing(problem, async () => {
      await ask("/save", { plate: one.plate, name: name.value, note: text.value, known: known.checked });
      await go(one.plate);
    }));
    edit([make("div", { className: "heading" }, make("h1", { textContent: `Edit ${one.plate}` })), make("section", { className: "panel" }, form)]);
  }

  return { refresh, keep: (vehicles) => { log = vehicles; }, show: (text) => go(plain(text)) };
}
