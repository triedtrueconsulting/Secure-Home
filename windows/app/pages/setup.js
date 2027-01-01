const $ = (selector) => document.querySelector(selector);
const STEPS = [...document.querySelectorAll("[data-step]")];
let drives = [];

function showOnly(id) {
  for (const part of document.querySelectorAll("main > section, main > form")) part.hidden = part.id !== id;
}

function list(selector, texts) {
  $(selector).replaceChildren(...texts.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
}

const sizes = () => drives.find(({ name }) => name === $("#choose").elements.drive.value);

function showSizes() {
  const { size } = $("#choose").elements;
  const drive = sizes();
  size.max = drive.most;
  size.value = drive.suggested;
  $("#most").textContent = `At most ${drive.most} GB. The rest stays free for Windows and your own files.`;
}

async function look() {
  showOnly("looking");
  let found;
  try {
    found = await window.app.ask("inspect");
  } catch (error) {
    return fail(error.message);
  }
  if (found.problems.length) {
    list("#problems", found.problems);
    return showOnly("blocked");
  }
  // After the restart there is nothing left to choose.
  if (found.chosen) return work("retry");
  drives = found.drives;
  $("#choose").elements.drive.replaceChildren(...drives.map(({ name, label, free }) =>
    new Option(`${name} ${label} (${Math.floor(free / 1e9)} GB free)`.replace("  ", " "), name, false, name === found.suggestion.drive)));
  list("#warnings", found.warnings);
  showSizes();
  showOnly("choose");
}

function progress(step, percent) {
  const now = STEPS.findIndex((item) => item.dataset.step === step);
  STEPS.forEach((item, index) => {
    item.className = index < now ? "done" : index === now ? "now" : "";
    item.lastElementChild.textContent = index === now ? (percent === undefined ? "Working" : `${percent}%`) : "";
  });
}

function fail(text) {
  $("#reason").textContent = text;
  $("#saved").textContent = "";
  showOnly("failed");
}

async function work(what, choice) {
  progress("windows");
  showOnly("working");
  try {
    const { result, text, storage } = await window.app.ask(what, choice);
    if (result === "restart") showOnly("restart");
    if (result === "problem") fail(text);
    if (result === "lost") {
      $("#lost-reason").textContent = text;
      $("#lost-storage").textContent = storage;
      $("#lost-saved").textContent = "";
      showOnly("lost");
    }
    if (result === "choice") {
      $("#choice-error").textContent = text;
      showOnly("choose");
    }
  } catch (error) {
    fail(error.message);
  }
}

window.app.onProgress((step, percent) => {
  progress(step, percent);
  showOnly("working");
});
$("#choose").elements.drive.addEventListener("change", showSizes);
$("#choose").addEventListener("submit", (event) => {
  event.preventDefault();
  $("#choice-error").textContent = "";
  const { drive, size } = $("#choose").elements;
  work("install", { drive: drive.value, maxGb: size.valueAsNumber });
});
$("#again").addEventListener("click", look);
$("#retry").addEventListener("click", look);
$("#lost-retry").addEventListener("click", look);
$("#replace").addEventListener("click", () => work("replace-engine"));
$("#restart-now").addEventListener("click", () => window.app.ask("restart-pc"));
for (const [button, note] of [["#report", "#saved"], ["#lost-report", "#lost-saved"]]) {
  $(button).addEventListener("click", async () => {
    const { text } = await window.app.ask("report");
    $(note).textContent = text;
  });
}
look();
