/* Keeps the till's page and its files on this computer, so the till opens without internet.
 *
 * It looks after the till's page only (its scope is the till). The page itself: the server
 * first, this computer's copy when the server cannot be reached. The app's own files: the
 * server first too, so a new version is never hidden behind an old one. Files from the CDNs
 * carry their version in the address: this computer's copy first, refreshed behind it.
 * Nothing but GETs; the till's questions to the server (search, sell, sync) always go to the
 * server, and the till keeps its own copy of the shelves for when they cannot.
 */
const KEPT = "till-{{ version }}";
const TILL = "{{ till }}";

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((n) => n.startsWith("till-") && n !== KEPT).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});

// The page lists what it loaded, the first time, before this was looking after it.
self.addEventListener("message", (event) => {
  const files = (event.data && event.data.keep) || [];
  event.waitUntil(
    caches.open(KEPT).then((kept) =>
      Promise.all(
        files.map((address) => {
          const own = new URL(address).origin === self.location.origin;
          return fetch(address, own ? { credentials: "same-origin" } : { mode: "no-cors" })
            .then((response) => (response.ok || response.type === "opaque" ? kept.put(address, response) : null))
            .catch(() => null);
        })
      )
    )
  );
});

function serverFirst(request, fallback) {
  return fetch(request)
    .then((response) => {
      if (response.ok) {
        const copy = response.clone();
        caches.open(KEPT).then((kept) => kept.put(request, copy));
      }
      return response;
    })
    .catch(() => caches.match(request).then((found) => found || (fallback ? fallback() : Response.error())));
}

function keptFirst(request) {
  return caches.match(request).then((found) => {
    const fresh = fetch(request)
      .then((response) => {
        if (response.ok || response.type === "opaque") {
          const copy = response.clone();
          caches.open(KEPT).then((kept) => kept.put(request, copy));
        }
        return response;
      })
      .catch(() => found || Response.error());
    return found || fresh;
  });
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const address = new URL(request.url);
  if (request.mode === "navigate") {
    if (address.pathname !== TILL) return;
    // Another store's till, kept under its own address, will do if this one is not.
    event.respondWith(serverFirst(request, () => caches.match(TILL, { ignoreSearch: true }).then((f) => f || Response.error())));
    return;
  }
  if (address.origin === self.location.origin) {
    if (address.pathname.startsWith(TILL)) return;
    if (address.pathname.startsWith("{{ static_url }}") || address.pathname.startsWith("/jsi18n")) {
      event.respondWith(serverFirst(request));
    }
    return;
  }
  event.respondWith(keptFirst(request));
});
