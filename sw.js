// Ohbus service worker: network-first with a cached fallback so the map,
// schedule, basemap, and Holo card keep working when the connection drops.
const CACHE = 'ohbus-v1';
const CORE = ['./', './index.html', './favicon.svg', './breck.jpg'];

self.addEventListener('install', event => {
 event.waitUntil(
  caches.open(CACHE).then(cache => cache.addAll(CORE)).catch(() => {}).then(() => self.skipWaiting())
 );
});

self.addEventListener('activate', event => {
 event.waitUntil(
  caches.keys()
   .then(keys => Promise.all(keys.filter(key => key !== CACHE).map(key => caches.delete(key))))
   .then(() => self.clients.claim())
 );
});

self.addEventListener('fetch', event => {
 const req = event.request;
 if (req.method !== 'GET') return;
 const url = new URL(req.url);
 if (url.origin !== location.origin) return;
 event.respondWith(
  fetch(req)
   .then(res => {
    if (res && res.ok) {
     const copy = res.clone();
     caches.open(CACHE).then(cache => cache.put(req, copy)).catch(() => {});
    }
    return res;
   })
   .catch(() => caches.match(req).then(hit => hit || caches.match('./index.html') || caches.match('./')))
 );
});
