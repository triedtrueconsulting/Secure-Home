// The Bluetooth part of the control center's Nearby tab.

const PROBLEMS = {
  no_adapter: "No Bluetooth adapter was found in the netbook.",
  no_le: "The netbook's Bluetooth is too old for this. A Bluetooth 4.0 or newer USB adapter will fix it.",
  blocked: "Bluetooth is switched off. Check the netbook's wireless key or switch.",
  error: "The netbook's Bluetooth stopped answering. Trying again every minute.",
};
const DISTANCES = {
  near: "Near, likely within 15 ft",
  medium: "Medium, roughly 10 to 50 ft",
  far: "Far, roughly 30 ft or more",
};
const OUTCOMES = {
  alert: "Alert",
  silent: "Held by silent mode",
  log: "Logged only",
};

function make(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function describe(event) {
  switch (event.kind) {
    case "known":
      return event.name;
    case "missing":
      return `${event.name} is no longer heard`;
    case "moved":
      return `${event.name} may have moved`;
    case "offline":
      return "Sensor offline";
    case "private":
      return event.count === 1 ? "Unknown phone or device" : `${event.count} unknown phones or devices`;
    default:
      return "Unknown device";
  }
}

function lasted(event) {
  if (!event.ended) return "Still here";
  const minutes = Math.round((event.ended - event.started) / 60);
  return minutes < 1 ? "Under a minute" : `${minutes} min`;
}

function table(headings, rows, empty) {
  if (!rows.length) return make("p", { textContent: empty });
  const head = make("tr", {}, ...headings.map((text) => make("th", { scope: "col", textContent: text })));
  const body = rows.map((cells) => make("tr", {}, ...cells.map((cell) => make("td", {}, cell ?? ""))));
  const wrap = make("div", {}, make("table", {}, make("thead", {}, head), make("tbody", {}, ...body)));
  wrap.style.overflowX = "auto";
  return wrap;
}

export function mount(root) {
  const message = make("p", { role: "status" });
  const status = make("div");
  const silent = make("input", { type: "checkbox" });
  const silentNote = make("p");
  const events = make("div");
  const devices = make("div");
  const form = enrollForm();
  const phone = phoneForm();
  const walk = walkForm();
  let timer;
  let busy = false;

  root.replaceChildren(
    make("h2", { textContent: "Bluetooth" }),
    status,
    make("label", { className: "check" }, silent, " Silent mode"),
    silentNote,
    message,
    form.element,
    make("h3", { textContent: "Add a worker's phone" }),
    phone.element,
    make("h3", { textContent: "Log" }),
    events,
    make("h3", { textContent: "Recognized devices" }),
    devices,
    make("h3", { textContent: "Distance walk test" }),
    walk.element,
    button("Learn what stays put again", () => {
      if (confirm("Forget the equipment list and learn it again? Alerts pause until learning ends."))
        act("learn", {});
    }),
  );
  silent.onchange = () => act("silent", { silent: silent.checked });

  function button(text, onclick) {
    return make("button", { type: "button", textContent: text, onclick });
  }

  async function act(action, data) {
    message.textContent = "";
    try {
      const response = await fetch(`/api/bluetooth/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      if (!response.ok) {
        const text = await response.text();
        let reason = text;
        try {
          reason = JSON.parse(text).error ?? text;
        } catch {
          // The answer was plain text.
        }
        throw new Error(reason);
      }
      await refresh();
      return true;
    } catch (error) {
      message.textContent = `That didn't work: ${error.message}`;
      await refresh();
      return false;
    }
  }

  function enrollForm() {
    const title = make("h3");
    const name = make("input", { type: "text", maxLength: 80, required: true });
    const kind = make(
      "select",
      {},
      make("option", { value: "worker", textContent: "A person's tag or device" }),
      make("option", { value: "equipment", textContent: "Equipment that stays here" }),
    );
    const agreed = make("input", { type: "checkbox" });
    const agreedLabel = make("label", { className: "check" }, agreed, " This person knows and agrees");
    const element = make(
      "form",
      { hidden: true },
      title,
      make("label", {}, "Name ", name),
      " ",
      make("label", {}, "Type ", kind),
      " ",
      agreedLabel,
      " ",
      make("button", { type: "submit", textContent: "Save" }),
      button("Cancel", () => (element.hidden = true)),
    );
    let id;
    kind.onchange = () => (agreedLabel.hidden = kind.value !== "worker");
    element.onsubmit = async (event) => {
      event.preventDefault();
      const data = { id, name: name.value, kind: kind.value, agreed: agreed.checked };
      if (await act("enroll", data)) element.hidden = true;
    };
    return {
      element,
      open(device) {
        id = device.id;
        title.textContent = `Name the device ending ${device.ends}`;
        name.value = "";
        kind.value = device.status === "equipment" ? "equipment" : "worker";
        kind.onchange();
        agreed.checked = false;
        element.hidden = false;
        element.scrollIntoView({ block: "center" });
        name.focus();
      },
    };
  }

  function phoneForm() {
    const name = make("input", { type: "text", maxLength: 80, required: true });
    const agreed = make("input", { type: "checkbox", required: true });
    const start = make(
      "form",
      {},
      make("p", {
        textContent:
          "Works for most iPhones and some Android phones. Others need a tag. The Bluetooth sensor pauses while you pair, for up to 3 minutes.",
      }),
      make("label", {}, "Name ", name),
      " ",
      make("label", { className: "check" }, agreed, " This person knows and agrees"),
      " ",
      make("button", { type: "submit", textContent: "Pair their phone" }),
    );
    start.onsubmit = async (event) => {
      event.preventDefault();
      if (await act("pair", { name: name.value, agreed: agreed.checked })) {
        name.value = "";
        agreed.checked = false;
      }
    };
    const steps = make("div");
    let shown;

    function show(pairing) {
      const key = JSON.stringify(pairing ?? null);
      if (key === shown) return; // keeps a half-typed code
      shown = key;
      start.hidden = Boolean(pairing);
      steps.replaceChildren();
      if (!pairing) return;
      const cancel = button("Cancel", () => act("pair_cancel", {}));
      const close = button("Close", () => act("pair_cancel", {}));
      const say = (text) => make("p", { textContent: text });
      switch (pairing.step) {
        case "waiting":
          steps.append(
            say(`On ${pairing.name}'s phone, open Bluetooth settings and tap Secure-Home. If it isn't listed, turn Bluetooth off and on.`),
            cancel,
          );
          break;
        case "confirm":
          steps.append(
            say(`Does ${pairing.name}'s phone show ${pairing.code}? If so, also tap Pair on the phone.`),
            button("Yes, it matches", () => act("pair_code", { code: true })),
            button("No", () => act("pair_code", { code: false })),
          );
          break;
        case "show":
          steps.append(say(`Type ${pairing.code} on ${pairing.name}'s phone.`), cancel);
          break;
        case "enter": {
          const code = make("input", { type: "text", inputMode: "numeric", maxLength: 6, required: true });
          const entry = make(
            "form",
            {},
            make("label", {}, `Code on ${pairing.name}'s phone `, code),
            " ",
            make("button", { type: "submit", textContent: "Send" }),
          );
          entry.onsubmit = (event) => {
            event.preventDefault();
            act("pair_code", { code: code.value });
          };
          steps.append(entry, cancel);
          break;
        }
        case "done":
          steps.append(
            say(`${pairing.name}'s phone is enrolled. They can now remove Secure-Home from the phone's Bluetooth list.`),
            close,
          );
          break;
        case "failed":
          steps.append(say(pairing.message), close);
          break;
        default:
          steps.append(say("Working…"), cancel);
      }
    }
    return { element: make("div", {}, start, steps), show };
  }

  function walkForm() {
    const device = make("select", { required: true });
    const zone = make("select", { required: true });
    const feet = make("input", { type: "number", min: 3, max: 500, required: true });
    const clear = button("Clear this sensor's results", () => act("walk_clear", { zone: zone.value }));
    const note = make("p", { role: "status" });
    const start = make(
      "form",
      {},
      make("p", {
        textContent:
          "Carry an enrolled phone or tag to a measured spot, such as 10, 30 and 60 ft from the sensor. Press Start, walk there within 30 seconds, then stand still for 45 seconds. Repeat for at least 3 distances.",
      }),
      make("label", {}, "Carry ", device),
      " ",
      make("label", {}, "Sensor ", zone),
      " ",
      make("label", {}, "Feet away ", feet),
      " ",
      make("button", { type: "submit", textContent: "Start" }),
      clear,
    );
    start.onsubmit = (event) => {
      event.preventDefault();
      act("walk", { id: /^\d+$/.test(device.value) ? Number(device.value) : device.value, zone: zone.value, feet: feet.valueAsNumber });
    };

    function fill(select, options) {
      const key = JSON.stringify(options);
      if (select.dataset.key === key) return;
      const chosen = select.value;
      select.dataset.key = key;
      select.replaceChildren(...options.map(([value, textContent]) => make("option", { value, textContent })));
      if (options.some(([value]) => String(value) === chosen)) select.value = chosen;
    }

    function show(data) {
      const people = (data.devices ?? []).filter((item) => item.kind === "worker");
      fill(device, people.map((item) => [item.id, item.name]));
      fill(zone, (data.zones ?? []).map((item) => [item.name, item.name]));
      const lines = [];
      if (!people.length) lines.push("Enroll a phone or tag first.");
      if (data.walk) {
        lines.push(
          data.walk.starts_in
            ? `Walk to ${data.walk.feet} ft from ${data.walk.zone}. Measuring starts in ${data.walk.starts_in} seconds.`
            : `Stand still at ${data.walk.feet} ft. ${data.walk.ends_in} seconds left.`,
        );
      } else if (data.walk_result) {
        const { zone: place, feet: away, worked } = data.walk_result;
        lines.push(
          worked
            ? `Measured ${place} at ${away} ft.`
            : `${place} barely heard the device at ${away} ft. That may be past its range.`,
        );
      }
      for (const item of data.zones ?? []) {
        if (!item.points?.length) continue;
        const list = item.points.join(", ");
        if (item.measured) lines.push(`${item.name}: measured at ${list} ft. Distances now show in feet.`);
        else if (item.points.length < data.walk_points)
          lines.push(`${item.name}: measured at ${list} ft. It needs ${data.walk_points - item.points.length} more.`);
        else lines.push(`${item.name}: measured at ${list} ft, but the signal didn't fade steadily. Spread the spots out or measure again.`);
      }
      note.textContent = lines.join(" ");
      start.querySelector("[type=submit]").disabled = Boolean(data.walk) || !people.length;
    }
    return { element: make("div", {}, start, note), show };
  }

  // With a walk test, a range in feet replaces the rough band.
  const away = (item) => (item.feet ? `About ${item.feet}` : DISTANCES[item.distance]);

  function show(data) {
    phone.show(data.pairing);
    walk.show(data);
    const lines = [];
    if (data.state === "stopped") lines.push("The Bluetooth sensor isn't running.");
    if (data.problem) lines.push(PROBLEMS[data.problem] ?? data.problem);
    if (data.state === "learning")
      lines.push(`Learning what stays put: ${Math.floor(data.learned * 100)}% done. Unknown device alerts start when it finishes.`);
    for (const zone of data.zones ?? []) {
      if (!zone.online) lines.push(`${zone.name}: offline.`);
      else
        lines.push(
          `${zone.name}: ${zone.private_now} ${zone.private_now === 1 ? "phone or other device" : "phones or other devices"} with a changing address in range. Usual: up to ${zone.private_usual}.`,
        );
    }
    lines.push("The place shown is the sensor that heard a device best. One sensor can't tell direction, and distance is a rough guess.");
    status.replaceChildren(...lines.map((text) => make("p", { textContent: text })));

    silent.checked = data.silent;
    silentNote.textContent = data.silent
      ? "Silent mode is on. Phone alerts, sounds and pop-ups are off. Everything is still logged."
      : "Unknown devices at night raise an alert. By day they are only logged.";

    events.replaceChildren(
      make("p", { textContent: `Entries are deleted after ${data.keep_days ?? 7} days unless saved with a reported incident.` }),
      table(
        ["Time", "What", "Place", "Rough distance", "Stayed", "Result", "Camera", ""],
        (data.events ?? []).map((event) => [
          new Date(event.started * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }),
          describe(event),
          event.zone,
          event.distance ? away(event) : ["unknown", "private"].includes(event.kind) ? "Can't tell" : "",
          [lasted(event), event.closer && "came closer", event.unusual && "unusual at that hour"].filter(Boolean).join(", "),
          OUTCOMES[event.outcome],
          event.camera,
          event.incident
            ? `Saved: ${event.incident}`
            : button("Save with incident", () => {
                const incident = prompt("Report number or incident date");
                if (incident) act("save", { id: event.id, incident });
              }),
        ]),
        "Nothing logged yet.",
      ),
    );
    devices.replaceChildren(
      table(
        ["Name", "Type", "Place", ""],
        (data.devices ?? []).map((device) => [
          device.name,
          device.phone ? "Person's phone" : device.kind === "worker" ? "Person's tag" : "Equipment",
          device.kind === "equipment" ? device.zone : "",
          button("Remove", () => {
            const person = device.kind === "worker" ? " This also deletes their entries in the log." : "";
            if (confirm(`Remove ${device.name}?${person}`)) act("remove", { id: device.id });
          }),
        ]),
        "None yet.",
      ),
    );
  }

  async function refresh() {
    clearTimeout(timer);
    if (!root.isConnected) return;
    // Don't redraw a page nobody can see.
    if (!document.hidden && root.offsetParent !== null) {
      try {
        const response = await fetch("/api/bluetooth");
        if (!response.ok) throw new Error(`error ${response.status}`);
        const data = await response.json();
        show(data);
        busy = Boolean(data.walk) || !["done", "failed", undefined].includes(data.pairing?.step);
      } catch (error) {
        message.textContent = `Couldn't load Bluetooth: ${error.message}`;
      }
    }
    clearTimeout(timer);
    timer = setTimeout(refresh, busy ? 2000 : 10000);
  }

  refresh();
  // A device on the map: its number there is the one that this sensor gave it.
  return { refresh, name: ({ number, ends, status }) => form.open({ id: number, ends, status }) };
}
