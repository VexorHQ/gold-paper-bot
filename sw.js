// Gold Scalper PWA — app shell only. Live MT5 data is never cached.
const CACHE = 'gold-scalper-shell-v25';
const SHELL = ['./', './index.html', './manifest.webmanifest', './icons/icon-180.png', './icons/icon-192.png', './icons/icon-512.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  // Never intercept live data / APIs / MQTT / GitHub state — always network.
  if (e.request.method !== 'GET' || url.origin !== self.location.origin || /\.(json|webmanifest)$/.test(url.pathname) && url.pathname.includes('state')) return;
  if (url.pathname.endsWith('.json')) return; // state/exness/market: network only
  // Page: network-first so dashboard updates land immediately, cache only as offline fallback.
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request,{cache:'no-cache'}).then((r) => {
      if(r.ok){const copy = r.clone();caches.open(CACHE).then((c) => c.put('./index.html', copy));}
      return r;
    }).catch(() => caches.match('./index.html')));
    return;
  }
  e.respondWith(caches.match(e.request).then((hit) => {
    const net = fetch(e.request,{cache:'no-cache'}).then((r) => { if(r.ok){const c = r.clone(); caches.open(CACHE).then((ch) => ch.put(e.request, c));} return r; }).catch(() => hit);
    return hit || net;
  }));
});
