/* Swing Scout service worker: only here so the app can be installed.
   It caches nothing, so you always get the latest nightly scan. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
