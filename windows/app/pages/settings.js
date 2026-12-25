const $ = (selector) => document.querySelector(selector);
const form = $("#settings");
const { drive, maxGb } = form.elements;
const FLAGS = ["startWithWindows", "fullScreen", "openOnAlert", "sound"];
let state = null;

function showDrive() {
  const same = state.storage.startsWith(drive.value);
  $("#moving").hidden = same;
  maxGb.value = same ? state.maxGb : state.drives.find(({ name }) => name === drive.value).suggested;
}

function draw() {
  $("#folder").textContent = state.storage;
  $("#used").textContent = `${Math.round(state.used)} GB of ${state.maxGb} GB`;
  const own = state.storage.slice(0, 2);
  const names = state.drives.map(({ name, label, free }) => new Option(`${name} ${label} (${Math.floor(free / 1e9)} GB free)`.replace("  ", " "), name, false, name === own));
  if (!state.drive) names.unshift(new Option(`${own} (not found)`, own, false, true));
  drive.replaceChildren(...names);
  maxGb.value = state.maxGb;
  for (const flag of FLAGS) form.elements[flag].checked = state[flag];
  $("#problem").textContent = [state.problem, state.phones].filter(Boolean).join(" ");
  $("#version").textContent = `Version ${state.version}, engine ${state.engine}`;
  $("#looking").hidden = true;
  form.hidden = false;
}

async function load() {
  state = await window.app.ask("settings");
  draw();
}

drive.addEventListener("change", showDrive);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#note").textContent = "";
  const wanted = { drive: drive.value, maxGb: maxGb.valueAsNumber };
  for (const flag of FLAGS) wanted[flag] = form.elements[flag].checked;
  const { saved, text } = await window.app.ask("save-settings", wanted);
  if (saved) await load();
  $("#problem").textContent = text ?? "";
  $("#note").textContent = saved ? "Saved." : "";
});
$("#back").addEventListener("click", () => window.app.ask("back"));
$("#open-folder").addEventListener("click", () => window.app.ask("open-folder"));
$("#report").addEventListener("click", async () => {
  const { text } = await window.app.ask("report");
  $("#note").textContent = text;
});
load().catch((error) => { $("#looking").textContent = error.message; });
