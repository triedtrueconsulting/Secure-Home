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
  const live = make("div");
  const events = make("div");
  const devices = make("div");
  const form = enrollForm();
  let timer;

  root.replaceChildren(
    make("h2", { textContent: "Bluetooth" }),
    status,
    make("label", {}, silent, " Silent mode"),
    silentNote,
    message,
    make("h3", { textContent: "In range now" }),
    live,
    form.element,
    make("h3", { textContent: "Log" }),
    events,
    make("h3", { textContent: "Recognized devices" }),
    devices,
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
    const agreedLabel = make("label", {}, agreed, " This person knows and agrees");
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
        agreed.checked = false;
        element.hidden = false;
        name.focus();
      },
    };
  }

  function show(data) {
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

    live.replaceChildren(
      table(
        ["Device", "Place", "Rough distance", "Here for", ""],
        (data.live ?? []).map((device) => [
          device.name ?? `Unknown, ends ${device.ends}`,
          device.zone,
          DISTANCES[device.distance],
          `${Math.round(device.seconds / 60)} min`,
          device.name ? "" : button("Name this device", () => form.open(device)),
        ]),
        "No unrecognized or enrolled devices with a fixed address in range.",
      ),
    );
    events.replaceChildren(
      make("p", { textContent: `Entries are deleted after ${data.keep_days ?? 7} days unless saved with a reported incident.` }),
      table(
        ["Time", "What", "Place", "Rough distance", "Stayed", "Result", "Camera", ""],
        (data.events ?? []).map((event) => [
          new Date(event.started * 1000).toLocaleString(),
          describe(event),
          event.zone,
          event.distance ? DISTANCES[event.distance] : ["unknown", "private"].includes(event.kind) ? "Can't tell" : "",
          lasted(event),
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
          device.kind === "worker" ? "Person" : "Equipment",
          device.kind === "equipment" ? device.zone : "",
          button("Remove", () => act("remove", { id: device.id })),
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
        show(await response.json());
      } catch (error) {
        message.textContent = `Couldn't load Bluetooth: ${error.message}`;
      }
    }
    clearTimeout(timer);
    timer = setTimeout(refresh, 10000);
  }

  refresh();
}
