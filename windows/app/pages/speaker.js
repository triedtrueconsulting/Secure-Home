window.app.onSound((name) => {
  const sound = document.getElementById(name);
  sound.currentTime = 0;
  sound.play();
});
