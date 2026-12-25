const studio = document.querySelector('[data-print-studio]');
if (studio) {
  const form = document.querySelector('#print-options');
  for (const select of form.querySelectorAll('select')) {
    select.addEventListener('change', () => form.requestSubmit());
  }
  const stage = document.querySelector('[data-print-stage]');
  const canvas = document.querySelector('[data-print-canvas]');
  const fitPreview = () => {
    const width = canvas.offsetWidth;
    const height = canvas.offsetHeight;
    if (!width || !height) return;
    const scale = Math.min(1, stage.clientWidth / width);
    canvas.style.transform = `scale(${scale})`;
    stage.style.height = `${Math.ceil(height * scale)}px`;
  };
  new ResizeObserver(fitPreview).observe(stage);
  window.addEventListener('load', fitPreview);
  document.fonts.ready.then(fitPreview);
  fitPreview();
  const turn = document.querySelector('#turn-tent');
  turn?.addEventListener('click', () => {
    const back = document.querySelector('#tent-rig').classList.toggle('show-back');
    turn.textContent = back ? 'Show front face ↻' : 'Show back face ↻';
    document.querySelector('#tent-side-label').textContent = `${back ? 'Back' : 'Front'} face · ${turn.dataset.faceSize}`;
  });
}
