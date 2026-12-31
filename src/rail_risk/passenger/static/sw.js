// Keeps the pages and the last answers on the device, for when there is no signal.
// The network is always asked first. A saved answer is marked, so the page can say how old it is.
const SHELL = "shell-16";
const FILES = ["/", "app.js", "more.js", "extra.js", "tickets.js", "money.js", "app.css", "icon.svg", "icon-192.png", "manifest.webmanifest"];
const KEEP = 40;
const WAIT_MS = 10000;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k !== SHELL && k !== "answers") await caches.delete(k);
    await self.clients.claim();
  })());
});

async function answer(request) {
  const cache = await caches.open("answers");
  try {
    const r = await fetch(request.url, { signal: AbortSignal.timeout(WAIT_MS) });
    if (r.ok) {
      await cache.delete(request.url);
      await cache.put(request.url, r.clone());
      const all = await cache.keys();
      for (const old of all.slice(0, Math.max(0, all.length - KEEP))) await cache.delete(old);
    }
    return r;
  } catch (err) {
    const old = await cache.match(request.url);
    if (!old) throw err;
    const headers = new Headers(old.headers);
    headers.set("X-Saved-Copy", "1");
    return new Response(old.body, { status: 200, headers });
  }
}

async function page(request) {
  const cache = await caches.open(SHELL);
  try {
    const r = await fetch(request);
    if (r.ok) await cache.put(request, r.clone());
    return r;
  } catch (err) {
    const old = await cache.match(request, { ignoreSearch: true });
    if (!old) throw err;
    return old;
  }
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/docs")) return;
  e.respondWith(url.pathname.startsWith("/api/") ? answer(e.request) : page(e.request));
});

// an alert sent while the page is closed. Every one must be shown, so there is always something to say
self.addEventListener("push", (e) => {
  let said = {};
  try { said = e.data.json(); } catch { /* shown in general words below */ }
  e.waitUntil(self.registration.showNotification(said.title || "Your journey has changed", {
    body: said.body || "Open it to see what to do.", tag: "journey", renotify: true, icon: "icon-192.png", data: { url: said.url },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  // only ever a page of this site
  const url = /^\/#\/follow\?[\w=&-]*$/.test(e.notification.data?.url || "") ? e.notification.data.url : "/#/saved";
  e.waitUntil(self.clients.matchAll({ type: "window" }).then(async (all) => {
    if (!all.length) return self.clients.openWindow(url);
    await all[0].focus();
    return e.notification.data?.url ? all[0].navigate(url).catch(() => null) : null;
  }));
});
