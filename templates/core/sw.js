/* The hospital system's service worker, version {{ version }}.

   It keeps the stylesheet, the scripts, the icons and the "no connection" page, and nothing
   else: no page and no answer from the server is ever stored, so no patient's details stay on
   the device. Pages always come from the server; when it cannot be reached, a page that says
   so is shown instead of the browser's own error. */
"use strict";

const CACHE = "hms-{{ version }}";
const OFFLINE = "{{ offline_url|escapejs }}";
const KEPT = {{ kept|safe }};
const STATIC = "{{ static_url|escapejs }}";

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (cache) {
      return cache.addAll([OFFLINE].concat(KEPT));
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (names) {
      return Promise.all(names.filter(function (name) {
        return name.indexOf("hms-") === 0 && name !== CACHE;
      }).map(function (name) { return caches.delete(name); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener("fetch", function (event) {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).catch(function () {
        return caches.match(OFFLINE);
      })
    );
    return;
  }

  // Our own static files: the kept copy at once, a fresh one fetched for next time.
  if (url.pathname.indexOf(STATIC) === 0 && KEPT.indexOf(url.pathname) !== -1) {
    event.respondWith(
      caches.open(CACHE).then(function (cache) {
        return cache.match(request).then(function (kept) {
          const fresh = fetch(request).then(function (response) {
            if (response.ok) cache.put(request, response.clone());
            return response;
          });
          return kept || fresh;
        });
      })
    );
  }
});
