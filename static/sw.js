// Kindle Vocab SRS service worker: cache the app shell only.
// API calls are network-first (reviews need live data / Cloudflare Access).
const CACHE = 'vocab-srs-v1';
const SHELL = ['/', '/manifest.json', '/icon-192.png', '/icon-512.png',
               '/icon-maskable-512.png', '/apple-touch-icon.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) {
    e.respondWith(fetch(e.request)); // network only; never cache review data
    return;
  }
  // Shell: network-first so updates land, cache fallback when offline.
  e.respondWith(fetch(e.request)
    .then(r => {
      if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
      return r;
    })
    .catch(() => caches.match(e.request, {ignoreSearch: true})));
});
