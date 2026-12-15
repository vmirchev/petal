document.addEventListener('submit', event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    // Run after inline confirmation handlers have had a chance to cancel.
    queueMicrotask(() => {
        if (event.defaultPrevented) return;
        const button = form.querySelector('button[type="submit"]');
        if (button) {
            button.disabled = true;
            button.textContent = form.enctype === 'multipart/form-data' ? 'Uploading…' : 'Please wait…';
        }
    });
});

const photoInput = document.querySelector('#photo-upload');
const photoPreview = document.querySelector('.upload-preview');
let previewUrl;
if (photoInput instanceof HTMLInputElement && photoPreview instanceof HTMLElement) {
    photoInput.addEventListener('change', () => {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        const file = photoInput.files?.[0];
        const image = photoPreview.querySelector('img');
        if (!(image instanceof HTMLImageElement) || !file || !['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
            photoPreview.hidden = true;
            return;
        }
        previewUrl = URL.createObjectURL(file);
        image.src = previewUrl;
        photoPreview.hidden = false;
    });
    window.addEventListener('pagehide', () => { if (previewUrl) URL.revokeObjectURL(previewUrl); });
}
window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
});

const pendingResults = () => [...document.querySelectorAll('.classification-result')]
    .filter(result => ['queued', 'processing'].includes(result.dataset.status));

let pollTimer;
let pollInFlight = false;

async function refreshResult(result) {
    const id = Number(result.dataset.photoId);
    if (!Number.isSafeInteger(id) || id < 1) return;

    try {
        const response = await fetch(`photo-status.php?id=${encodeURIComponent(id)}`, {
            credentials: 'same-origin',
            cache: 'no-store',
        });
        if (response.status === 401) {
            window.location.assign('verify-code.php');
            return;
        }
        if (response.status === 404) {
            result.dataset.status = 'unavailable';
            result.innerHTML = '<p>This photo is no longer available. Refresh the page to update your collection.</p>';
            return;
        }
        if (!response.ok) return;

        const data = await response.json();
        if (typeof data.html !== 'string' || typeof data.status !== 'string') return;
        result.innerHTML = data.html;
        result.dataset.status = data.status;
    } catch {
        // A temporary connection failure is checked again on the next poll.
    }
}

async function pollResults() {
    if (document.visibilityState === 'hidden' || pollInFlight) return;
    const results = pendingResults();
    if (results.length === 0) return;
    pollInFlight = true;
    await Promise.all(results.map(refreshResult));
    pollInFlight = false;
    if (document.visibilityState === 'visible' && pendingResults().length > 0) {
        pollTimer = window.setTimeout(pollResults, 5000);
    }
}

if (pendingResults().length > 0) {
    pollTimer = window.setTimeout(pollResults, 5000);
    document.addEventListener('visibilitychange', () => {
        window.clearTimeout(pollTimer);
        if (document.visibilityState === 'visible') pollResults();
    });
}
