/* ROtalk PWA 서비스 워커 (v2.1.0)
 * - 앱 셸(/, 아이콘, 매니페스트, 오프라인 안내)은 미리 캐시
 * - /api/* 는 절대 캐시하지 않고 네트워크로 그대로 통과 (실시간 채팅 데이터)
 * - 이모티콘 그림·아이콘 같은 정적 파일은 캐시 우선 + 백그라운드 갱신
 * - 새 배포가 올라오면 바로 활성화한다 (skipWaiting + clients.claim)
 * - 새 메시지 Web Push → 상단 알림, 알림을 누르면 로톡으로 바로 열림
 * - data.test === true 이면 앱을 보고 있어도 알림을 띄운다 (테스트 알림)
 */
const CACHE = "rotalk-shell-v21";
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

/* 앱에서 "지금 업데이트"를 누르면 대기 중인 워커를 바로 올린다 */
self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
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

/* ── 새 메시지 알림 ──────────────────────────────────────── */
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = { body: (event.data && event.data.text && event.data.text()) || "" };
  }
  const title = data.title || "로톡";
  const body = data.body || "새 메시지가 왔어요";
  const isTest = data.test === true;

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((list) => {
        // 지금 이 창을 보고 있으면 알림을 띄우지 않는다 (대화창에 이미 보인다)
        // 단, 테스트 알림은 "정말 뜨는지" 눈으로 확인하는 것이 목적이라 항상 띄운다.
        const visible = list.some((c) => c.focused && c.visibilityState === "visible");
        if (visible && !isTest) return undefined;
        return self.registration.showNotification(title, {
          body: body,
          icon: "/icons/icon-192.png",
          badge: "/icons/icon-192.png",
          tag: data.tag || (isTest ? "rotalk-test" : "rotalk"),
          renotify: true,
          vibrate: [90, 40, 90],
          data: { url: data.url || "/", ts: data.ts || Date.now(), test: isTest }
        });
      })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((list) => {
        for (const client of list) {
          if (client.url.indexOf(self.location.origin) === 0) {
            return client.focus().then((c) => {
              if (c && c.postMessage) c.postMessage({ type: "rotalk-push-open", url: target });
              return c;
            });
          }
        }
        return self.clients.openWindow(target);
      })
  );
});
