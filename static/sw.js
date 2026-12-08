// 이슈 레이더 서비스 워커: 앱 화면은 바로 뜨게, 소식은 최신 우선 + 끊기면 마지막 내용
const SHELL = "radar-shell-v2";
const DATA = "radar-data-v2";
const FILES = ["./", "index.html", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => ![SHELL, DATA].includes(k)).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;

  // 소식·영상 (PC 서버 api/ 또는 GitHub Pages data/): 네트워크 먼저, 실패하면 마지막으로 받은 것
  if (u.pathname.includes("/api/") || u.pathname.includes("/data/")) {
    if (u.pathname.endsWith("/api/preview")) return;
    e.respondWith(fetch(e.request).then(r => {
      if (r.ok) { const copy = r.clone(); caches.open(DATA).then(c => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request).then(r => r || new Response(
      JSON.stringify({offline: true, feed: [], hot: [], videos: [], shorts: [], counts: {}, updated: 0}),
      {headers: {"Content-Type": "application/json"}}))));
    return;
  }

  // 앱 화면: 네트워크 먼저(수정 바로 반영), 끊기면 저장본
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(SHELL).then(c => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request, {ignoreSearch: true}).then(r => r || caches.match("./"))));
});
