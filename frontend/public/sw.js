const CACHE_NAME = 'gatepool-shell-v1';
const INDEX_URL = '/index.html';
const SHELL_URLS = [
  '/',
  INDEX_URL,
  '/manifest.webmanifest',
  '/icons/icon.svg',
  '/icons/icon-maskable.svg',
];

async function precacheShell() {
  const cache = await caches.open(CACHE_NAME);
  await Promise.allSettled(
    SHELL_URLS.map((url) => cache.add(new Request(url, { cache: 'reload' })))
  );

  try {
    const response = await fetch(INDEX_URL, { cache: 'reload' });
    if (!response.ok) return;

    await cache.put(INDEX_URL, response.clone());
    const html = await response.text();
    const assetUrls = Array.from(
      html.matchAll(/(?:src|href)="(\/assets\/[^"?#]+)"/g),
      (match) => match[1]
    );

    await Promise.allSettled(
      [...new Set(assetUrls)].map((url) =>
        cache.add(new Request(url, { cache: 'reload' }))
      )
    );
  } catch {
    // A later online visit will refresh the shell cache.
  }
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    precacheShell()
      .catch(() => undefined)
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith('gatepool-') && key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

async function handleNavigation(request) {
  try {
    const response = await fetch(request);
    if (response.ok) {
      const cache = await caches.open(CACHE_NAME);
      cache.put(request, response.clone()).catch(() => undefined);
    }
    return response;
  } catch {
    const cache = await caches.open(CACHE_NAME);
    const cached =
      (await cache.match(request)) ||
      (await cache.match(INDEX_URL)) ||
      (await cache.match('/'));
    if (cached) return cached;
    return new Response(
      '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>GatePool Offline</title></head><body style="font-family:sans-serif;padding:24px"><h1>GatePool is offline</h1><p>Reconnect to load the latest campus pool.</p></body></html>',
      { status: 200, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
    );
  }
}

async function handleAsset(event, request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  const networkPromise = fetch(request)
    .then(async (response) => {
      if (response.ok && (response.type === 'basic' || response.type === 'default')) {
        await cache.put(request, response.clone());
      }
      return response;
    })
    .catch(() => undefined);

  if (cached) {
    event.waitUntil(networkPromise);
    return cached;
  }

  const networkResponse = await networkPromise;
  if (networkResponse) return networkResponse;

  return new Response('Offline asset unavailable', {
    status: 504,
    statusText: 'Gateway Timeout',
  });
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

  if (request.mode === 'navigate') {
    event.respondWith(handleNavigation(request));
    return;
  }

  event.respondWith(handleAsset(event, request));
});
