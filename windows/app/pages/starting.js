const LATE_MS = 180_000;
const show = (id) => { document.getElementById(id).hidden = false; };

setTimeout(() => { show("late"); show("help"); }, LATE_MS);
document.getElementById("report").addEventListener("click", async () => {
  const { text } = await window.app.ask("report");
  document.getElementById("saved").textContent = text;
});
