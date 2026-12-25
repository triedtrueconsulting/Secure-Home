window.app.onSound((name) => {
  const sound = document.getElementById(name);
  sound.currentTime = 0;
  sound.play();
});

// The sound buttons. Only one plays at a time.
const button = document.getElementById("button");
let playing = null;
function finish(problem) {
  if (!playing) return;
  const id = playing;
  playing = null;
  window.app.soundEnded(id, problem);
}
button.addEventListener("ended", () => finish());
button.addEventListener("error", () => finish("unreadable"));
window.app.onButton(async (name, id) => {
  playing = null;
  button.pause();
  if (!name) return;
  playing = id;
  button.src = `../assets/generated/sounds/${name}.ogg`;
  try {
    await button.play();
  } catch (error) {
    // A newer sound ends this one the same way, which is not a problem.
    if (error.name !== "AbortError") finish(error.name);
  }
});
