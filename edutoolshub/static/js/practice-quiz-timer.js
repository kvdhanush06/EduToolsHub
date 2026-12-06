(() => {
  const timer = document.querySelector("[data-practice-timer]");
  if (!timer) return;

  const display = timer.querySelector("[data-timer-display]");
  const controls = timer.querySelector("[data-timer-controls]");
  const pauseButton = timer.querySelector("[data-timer-pause]");
  const disableButton = timer.querySelector("[data-timer-disable]");
  const expiredMessage = timer.querySelector("[data-timer-expired]");
  const disabledMessage = timer.querySelector("[data-timer-disabled]");
  let remainingMilliseconds = Number(timer.dataset.durationSeconds) * 1000;
  let lastUpdatedAt = Date.now();
  let isPaused = false;

  function renderTime() {
    const remainingSeconds = Math.ceil(remainingMilliseconds / 1000);
    const minutes = Math.floor(remainingSeconds / 60);
    const seconds = remainingSeconds % 60;
    display.textContent = `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function tick() {
    const now = Date.now();
    if (!isPaused) {
      remainingMilliseconds = Math.max(0, remainingMilliseconds - (now - lastUpdatedAt));
    }
    lastUpdatedAt = now;
    renderTime();
    if (remainingMilliseconds === 0) {
      window.clearInterval(intervalId);
      pauseButton.disabled = true;
      expiredMessage.hidden = false;
    }
  }

  const intervalId = window.setInterval(tick, 500);
  pauseButton.addEventListener("click", () => {
    isPaused = !isPaused;
    lastUpdatedAt = Date.now();
    pauseButton.textContent = isPaused ? "Resume timer" : "Pause timer";
    pauseButton.setAttribute("aria-pressed", String(isPaused));
  });
  disableButton.addEventListener("click", () => {
    window.clearInterval(intervalId);
    controls.hidden = true;
    disabledMessage.hidden = false;
  });
})();
