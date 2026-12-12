/* ROtalk PWA 서비스 워커
 * - 앱 셸(/, 아이콘, 매니페스트, 오프라인 안내)은 미리 캐시
 * - /api/* 는 절대 캐시하지 않고 네트워크로 그대로 통과 (실시간 채팅 데이터)
 * - 이모티콘 그림·아이콘 같은 정적 파일은 캐시 우선 + 백그라운드 갱신
 * - 오프라인이면 앱 셸/안내 화면으로 응답
 */
const CACHE = "rotalk-shell-v1";
const OFFLINE_URL = "/offline.html";
const SHELL = [
  "/",
  "/offline.html",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon-maskable-512.png",
  "/icons/apple-touch-icon.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL).catch(() => undefined))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
      )
      .then(() => self.clients.claim())
  );
});

function isApi(url) {
  return url.pathname.startsWith("/api/");
}

function isStaticAsset(url) {
  return (
    url.pathname.startsWith("/icons/") ||
    url.pathname.startsWith("/stickers_img/") ||
    /\.(?:png|webp|jpg|jpeg|svg|ico|woff2?)$/i.test(url.pathname)
  );
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return; // 업로드/전송은 그대로 네트워크로

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // 실시간 데이터: 네트워크 우선, 캐시 없음
  if (isApi(url)) {
    event.respondWith(
      fetch(req).catch(
        () =>
          new Response(
            JSON.stringify({ ok: false, error: "오프라인 상태예요. 연결을 확인해 주세요." }),
            { status: 503, headers: { "Content-Type": "application/json; charset=utf-8" } }
          )
      )
    );
    return;
  }

  // 앱 셸(화면 이동): 네트워크 우선 → 캐시 → 오프라인 안내
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put("/", copy)).catch(() => undefined);
          return res;
        })
        .catch(() =>
          caches
            .match("/")
            .then((hit) => hit || caches.match(OFFLINE_URL))
            .then((hit) => hit || new Response("오프라인 상태예요.", { status: 503 }))
        )
    );
    return;
  }

  // 정적 파일: 캐시 우선 + 백그라운드 갱신
  if (isStaticAsset(url)) {
    event.respondWith(
      caches.match(req).then((hit) => {
        const network = fetch(req)
          .then((res) => {
            if (res && res.ok) {
              const copy = res.clone();
              caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => undefined);
            }
            return res;
          })
          .catch(() => hit);
        return hit || network;
      })
    );
    return;
  }

  // 그 외: 네트워크, 실패하면 캐시
  event.respondWith(fetch(req).catch(() => caches.match(req)));
});
