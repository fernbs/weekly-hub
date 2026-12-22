const CACHE = 'ferlin-v11';
const PRECACHE = ['./', './index.html', './app.js?v=11', './styles.css?v=11', './manifest.json'];

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(PRECACHE.map(path => new Request(path, {cache:'reload'})));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const old = (await caches.keys()).filter(key => key.startsWith('ferlin-') && key !== CACHE);
    const cache = await caches.open(CACHE);
    // Keep the last edition readable during an offline upgrade.
    for (const name of old) {
      const previous = await caches.open(name);
      for (const section of ['news', 'plans', 'concerts']) {
        const path = './data/' + section + '.json';
        const copy = await previous.match(path, {ignoreSearch:true});
        if (copy && !await cache.match(path)) await cache.put(path, copy).catch(()=>{});
      }
      await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || !request.url.startsWith(self.registration.scope)) return;
  const url = new URL(request.url);
  const page = request.mode === 'navigate';
  if (!page && !/\.(js|css|json)$/.test(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const key = page ? './index.html' : request;
    try {
      const response = await fetch(request, {cache:'no-cache'});
      if (response.ok) await cache.put(key,response.clone()).catch(()=>{});
      if (response.status < 500) return response;
    } catch {}
    return (await cache.match(key,{ignoreSearch:true})) || new Response('',{status:503});
  })());
});
