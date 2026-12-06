document.addEventListener('click', function (event) {
  const button = event.target.closest('[data-audio-target]');
  if (!button) return;
  const player = document.getElementById(button.dataset.audioTarget);
  const status = document.getElementById('audio-status');
  if (!player) return;
  player.play().catch(function () {
    if (status) status.textContent = 'Audio playback is unavailable for this word.';
  });
});
