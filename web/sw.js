// Minimal service worker: makes HomeDesk installable as an app. It deliberately
// caches nothing, so updates to the hub's web files show up immediately.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
