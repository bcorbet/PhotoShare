const csrf = document.querySelector('meta[name="csrf-token"]').content;
const form = document.querySelector('#upload-form');
let files = [];
let objectUrls = [];
let uploading = false;
const photoInput = document.querySelector('#photos');
const uploadButton = document.querySelector('#upload-button');
const status = document.querySelector('#upload-status');
const summary = document.querySelector('#selection-summary');

function selectFiles(incoming) {
  if (uploading) return;
  files = Array.from(incoming);
  for (const url of objectUrls) URL.revokeObjectURL(url);
  objectUrls = [];
  const previews = document.querySelector('#selected-previews');
  previews.replaceChildren();
  for (const file of files.slice(0, 6)) {
    const img = document.createElement('img');
    img.alt = file.name;
    img.src = URL.createObjectURL(file);
    objectUrls.push(img.src);
    img.addEventListener('error', () => img.remove());
    previews.append(img);
  }
  if (files.length > 6) {
    const extra = document.createElement('span');
    extra.className = 'preview-extra';
    extra.textContent = `+${files.length - 6} more`;
    previews.append(extra);
  }
  summary.textContent = files.length ? `${files.length} photo${files.length === 1 ? '' : 's'} selected · Ready when you are.` : 'Choose a few favorites, or share them all.';
  uploadButton.disabled = !files.length;
  status.replaceChildren();
}

if (form) {
  photoInput.addEventListener('change', () => selectFiles(photoInput.files));
  const dropZone = document.querySelector('#drop-zone');
  dropZone.addEventListener('dragover', event => { event.preventDefault(); if (!uploading) dropZone.classList.add('dragging'); });
  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragging'));
  dropZone.addEventListener('drop', event => { event.preventDefault(); dropZone.classList.remove('dragging'); selectFiles(event.dataTransfer.files); });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (uploading || !files.length) return;
    uploading = true;
    uploadButton.disabled = true;
    photoInput.disabled = true;
    const guest = form.elements.guest.value;
    const caption = form.elements.caption.value;
    const batch = [...files];
    const failures = [];
    const progress = document.querySelector('#upload-progress');
    const progressLabel = document.querySelector('#progress-label');
    document.querySelector('#progress-wrap').hidden = false;
    status.replaceChildren();
    let succeeded = 0;
    for (const [index, file] of batch.entries()) {
      progressLabel.textContent = `Sharing photo ${index + 1} of ${batch.length}… Keep this page open.`;
      const payload = new FormData();
      payload.append('photo', file);
      payload.append('guest', guest);
      payload.append('caption', caption);
      try {
        await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open('POST', '/api/upload');
          xhr.timeout = 180000;
          xhr.setRequestHeader('X-CSRF-Token', csrf);
          xhr.upload.onprogress = event => {
            if (event.lengthComputable) progress.value = ((index + event.loaded / event.total) / batch.length) * 100;
          };
          xhr.onload = () => {
            if (xhr.status === 201) resolve();
            else {
              let message = 'Could not upload. Please try again.';
              try { message = JSON.parse(xhr.responseText).error || message; } catch { /* A reverse proxy may return HTML. */ }
              reject(new Error(message));
            }
          };
          xhr.onerror = () => reject(new Error('Connection interrupted. Check your connection and try again.'));
          xhr.ontimeout = () => reject(new Error('The upload timed out. Check the gallery before retrying.'));
          xhr.send(payload);
        });
        succeeded++;
      } catch (error) { failures.push({ file, message: error.message }); }
      progress.value = ((index + 1) / batch.length) * 100;
    }
    uploading = false;
    photoInput.disabled = false;
    selectFiles(failures.map(item => item.file));
    document.querySelector('#progress-wrap').hidden = true;
    const note = document.createElement('p');
    note.className = failures.length ? 'error' : 'success';
    note.textContent = `${succeeded} photo${succeeded === 1 ? '' : 's'} saved. ${failures.length ? 'Only the photos below need another try.' : 'Thank you for helping us remember our day! ♡'}`;
    status.append(note);
    for (const failure of failures) {
      const item = document.createElement('p');
      item.className = 'error';
      item.textContent = `${failure.file.name}: ${failure.message}`;
      status.append(item);
    }
    if (!failures.length) {
      photoInput.value = '';
      form.elements.caption.value = '';
      summary.textContent = 'All tucked away. You can always share more.';
    }
    if (succeeded && gallery) await loadGallery(true);
  });
  window.addEventListener('beforeunload', event => { if (uploading) { event.preventDefault(); event.returnValue = ''; } });
}

const gallery = document.querySelector('[data-gallery]');
let page = 1;
let loadingGallery = false;
const lightbox = document.querySelector('#lightbox');
let lastPhotoButton;
if (lightbox) {
  const close = () => { lightbox.close(); document.querySelector('#lightbox-image').src = ''; lastPhotoButton?.focus(); };
  lightbox.querySelector('button').addEventListener('click', close);
  lightbox.addEventListener('click', event => { if (event.target === lightbox) close(); });
  for (const link of document.querySelectorAll('[data-photo-preview]')) {
    link.addEventListener('click', event => {
      event.preventDefault();
      lastPhotoButton = link;
      const image = document.querySelector('#lightbox-image');
      image.src = link.href;
      image.alt = link.querySelector('img').alt;
      document.querySelector('#lightbox-caption').textContent = link.dataset.caption;
      lightbox.showModal();
    });
  }
}

const deleteDialog = document.querySelector('#delete-photo-dialog');
if (deleteDialog) {
  let deleteTrigger;
  for (const link of document.querySelectorAll('[data-delete-photo]')) {
    link.addEventListener('click', event => {
      event.preventDefault();
      deleteTrigger = link;
      document.querySelector('#delete-photo-form').action = link.href;
      document.querySelector('#delete-photo-page').value = link.dataset.page;
      document.querySelector('#delete-photo-filename').textContent = link.dataset.filename;
      document.querySelector('#delete-photo-image').src = link.dataset.preview;
      deleteDialog.showModal();
      document.querySelector('#cancel-photo-delete').focus();
    });
  }
  document.querySelector('#cancel-photo-delete').addEventListener('click', () => deleteDialog.close());
  deleteDialog.addEventListener('close', () => {
    document.querySelector('#delete-photo-image').removeAttribute('src');
    deleteTrigger?.focus();
  });
  document.querySelector('#delete-photo-form').addEventListener('submit', event => {
    const button = event.submitter;
    if (button) { button.disabled = true; button.textContent = 'Moving to Trash…'; }
  });
}

async function loadGallery(reset = false) {
  if (!gallery || loadingGallery) return;
  loadingGallery = true;
  const grid = document.querySelector('#gallery-grid');
  const more = document.querySelector('#load-more');
  const message = document.querySelector('#gallery-status');
  const refresh = document.querySelector('#refresh-gallery');
  more.disabled = refresh.disabled = true;
  message.textContent = 'Gathering the memories…';
  try {
    const requestedPage = reset ? 1 : page;
    const response = await fetch(`/api/photos?page=${requestedPage}`, { cache: 'no-store' });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 403) { grid.replaceChildren(); document.querySelector('#gallery-empty').hidden = true; more.hidden = true; }
      throw new Error(result.error || 'Could not load photos.');
    }
    if (reset) grid.replaceChildren();
    for (const photo of result.photos) {
      const card = document.createElement('figure');
      card.className = 'photo-card';
      const open = document.createElement('button');
      open.type = 'button';
      open.className = 'photo-open';
      open.setAttribute('aria-label', `Open photo${photo.guest ? ` from ${photo.guest}` : ''}`);
      const image = document.createElement('img');
      image.loading = 'lazy';
      image.src = `/photos/${photo.id}/preview`;
      image.alt = photo.caption || `Wedding memory${photo.guest ? ` from ${photo.guest}` : ''}`;
      open.append(image);
      open.addEventListener('click', () => {
        lastPhotoButton = open;
        const expanded = document.querySelector('#lightbox-image');
        expanded.src = image.src;
        expanded.alt = image.alt;
        document.querySelector('#lightbox-caption').textContent = [photo.caption, photo.guest ? `With love, ${photo.guest}` : ''].filter(Boolean).join(' · ');
        lightbox.showModal();
      });
      const caption = document.createElement('figcaption');
      const author = document.createElement('span');
      author.textContent = photo.guest || 'A lovely guest';
      caption.append(author);
      if (photo.caption) { const note = document.createElement('p'); note.textContent = photo.caption; caption.append(note); }
      if (gallery.dataset.admin === 'true') {
        const download = document.createElement('a');
        download.href = `/photos/${photo.id}/original`;
        download.textContent = 'Download original ↓';
        caption.append(document.createElement('br'), download);
      }
      card.append(open, caption);
      grid.append(card);
    }
    page = requestedPage + 1;
    more.hidden = !result.has_more;
    document.querySelector('#gallery-empty').hidden = grid.children.length > 0;
    message.textContent = '';
  } catch (error) { message.textContent = error.message || 'Could not load photos. Please refresh the album.'; }
  finally { loadingGallery = false; more.disabled = refresh.disabled = false; }
}

if (gallery) {
  document.querySelector('#refresh-gallery').addEventListener('click', () => loadGallery(true));
  document.querySelector('#load-more').addEventListener('click', () => loadGallery());
  loadGallery();
}
document.querySelector('#print-button')?.addEventListener('click', () => window.print());
