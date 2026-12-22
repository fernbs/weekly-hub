const CACHE = 'ferlin-v7';
const PRECACHE = ['./', './index.html', './app.js', './styles.css', './manifest.json'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k.startsWith('ferlin-') && k !== CACHE).map(k => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);

  // Only handle same-origin requests
  if (url.origin !== self.location.origin) return;

  // Network-first for JSON data — always fresh when online
  if (url.pathname.includes('/data/') || /\.(js|css)$/.test(url.pathname)) {
    e.respondWith(
      fetch(e.request)
        .then(res => {
          if (res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then(c => c.put(e.request, clone));
          }
          return res;
        })
        .catch(() => caches.match(e.request).then(cached =>
          cached || new Response('', {status:503})
        ))
    );
    return;
  }

  // Fetch the current shell while online. Cached HTML remains available offline.
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).then(async response => {
      if (response.ok) await (await caches.open(CACHE)).put(e.request, response.clone());
      return response;
    }).catch(() => caches.match(e.request).then(r => r || caches.match('./index.html'))));
    return;
  }
  // Cache-first for shell (HTML, manifest, icons)
  e.respondWith(
    caches.match(e.request).then(cached => cached || fetch(e.request))
  );
});
