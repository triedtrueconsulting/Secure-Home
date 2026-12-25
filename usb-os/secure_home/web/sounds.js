/** The Sounds page: choose where, then press a sound. */

const STOP = "M6 6h12v12H6z";

function element(name, properties = {}, ...children) {
  const made = Object.assign(document.createElement(name), properties);
  made.append(...children);
  return made;
}

export function mount(page, { get, post }) {
  let place = null;
  let places = "";
  let newest = 0;
  const where = element("div", { className: "choices" });
  where.setAttribute("role", "radiogroup");
  where.setAttribute("aria-label", "Where to play it");
  const state = element("p", { className: "playing" });
  state.setAttribute("role", "status");
  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("class", "icon");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("aria-hidden", "true");
  const square = document.createElementNS("http://www.w3.org/2000/svg", "path");
  square.setAttribute("d", STOP);
  icon.append(square);
  const stop = element("button", { type: "button", className: "stop" }, icon, "Stop");
  const board = element("div", { className: "boards" });

  function say(text, wrong = false) {
    state.textContent = text;
    state.classList.toggle("error", wrong);
  }

  function mark(button) {
    for (const other of board.querySelectorAll("[data-playing]")) delete other.dataset.playing;
    if (button) button.dataset.playing = "";
  }

  async function play(sound, button) {
    const number = ++newest;
    mark(button);
    say(place.id === "Here"
      ? `Playing ${sound.name}`
      : `Sending ${sound.name} to ${place.name}. A sleeping camera needs a moment to wake up`);
    let problem = "";
    try {
      await post("/api/sounds/play", { sound: sound.id, place: place.id });
    } catch (error) {
      problem = error.message;
    }
    if (number !== newest) return; // another button was pressed since
    mark(null);
    say(problem, Boolean(problem));
  }

  stop.addEventListener("click", async () => {
    newest++;
    mark(null);
    say("Stopped");
    try {
      await post("/api/sounds/stop", {});
    } catch (error) {
      say(error.message, true);
    }
  });

  function drawPlaces(found) {
    if (places === JSON.stringify(found)) return;
    places = JSON.stringify(found);
    place = found.find(({ id }) => id === place?.id) ?? found[0];
    where.replaceChildren(...found.map((one) => {
      const input = element("input", { type: "radio", name: "place", checked: one.id === place.id });
      input.addEventListener("change", () => { place = one; });
      return element("label", {}, input, element("span", { textContent: one.name }));
    }));
  }

  page.replaceChildren(
    element("div", { className: "heading" }, element("h1", { textContent: "Sounds" }), stop),
    where, state, board,
  );

  return {
    async refresh() {
      const { groups, places: found } = await get("/api/sounds");
      drawPlaces(found);
      if (board.childElementCount) return;
      board.replaceChildren(...groups.map((group) => element(
        "section", {},
        element("h2", { textContent: group.name }),
        element("div", { className: "pads" }, ...group.sounds.map((sound) => {
          const button = element("button", { type: "button", className: "quiet", textContent: sound.name });
          button.addEventListener("click", () => play(sound, button));
          return button;
        })),
      )));
    },
  };
}
