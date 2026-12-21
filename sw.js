// Gold Scalper PWA — app shell only. Live MT5 data is never cached.
const CACHE = 'gold-scalper-shell-v34';
const SHELL = ['./', './index.html', './manifest.webmanifest', './icons/icon-180.png', './icons/icon-192.png', './icons/icon-512.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE)
    .then((c) => Promise.allSettled(SHELL.map((u) => c.add(u))))
    .then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys()
    .then((ks) => Promise.all(ks
      .filter((k) => k.startsWith('gold-scalper-shell-') && k !== CACHE)
      .map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.endsWith('.json')) return; // live state: network only
  const shellPath = url.pathname.endsWith('/') || url.pathname.endsWith('/index.html');
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request, {cache: 'no-cache'}).then((r) => {
      if (r.ok && shellPath) {
        const copy = r.clone();
        e.waitUntil(caches.open(CACHE).then((c) => c.put('./index.html', copy)));
      }
      return r;
    }).catch(() => caches.match('./index.html')));
    return;
  }
  // Manifest: network-first so install metadata updates land.
  if (url.pathname.endsWith('.webmanifest')) {
    e.respondWith(fetch(e.request, {cache: 'no-cache'}).then((r) => {
      if (r.ok) { const copy = r.clone(); e.waitUntil(caches.open(CACHE).then((c) => c.put(e.request, copy))); }
      return r;
    }).catch(() => caches.match(e.request)));
    return;
  }
  e.respondWith(caches.match(e.request).then((hit) => {
    const net = fetch(e.request, {cache: 'no-cache'}).then((r) => {
      if (r.ok) { const c = r.clone(); e.waitUntil(caches.open(CACHE).then((ch) => ch.put(e.request, c))); }
      return r;
    }).catch(() => hit);
    return hit || net;
  }));
});
