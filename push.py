"""로톡 Web Push — VAPID 키 자동 생성·DB 보관 + 방 단위 알림 발송.

동작
- 앱이 처음 켜질 때 VAPID 키 쌍이 없으면 만들어 `app_settings` 테이블에 저장한다.
  (환경변수에 키를 넣어 두지 않아도 바로 동작 — Render 재배포에도 그대로 유지)
- `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` 환경변수가 있으면 그것을 먼저 쓴다.
- 메시지가 저장되면 **보낸 사람을 뺀** 그 방의 알림 켜진 구독에게만 푸시한다.
- 발송은 백그라운드 스레드에서 한다 (메시지 응답이 느려지지 않게).
- 알림 내용에는 닉네임과 미리보기만 담는다. 인원수·참여자·읽음 정보는 넣지 않는다.

키 형식
- private: base64url(raw 32바이트 스칼라)  ← py_vapid 가 그대로 받는다
- public : base64url(압축하지 않은 P-256 공개키 65바이트)  ← 브라우저 applicationServerKey
"""

from __future__ import annotations

import base64
import json
import os
import queue
import threading
import time

import db

PRIV_SETTING = "vapid_private_key"
PUB_SETTING = "vapid_public_key"
DEFAULT_SUBJECT = "mailto:rotalk-pwa@example.com"
MAX_ENDPOINT = 1200
PUSH_TTL = 3600

_keys = None            # (public_b64u, private_b64u)
_keys_lock = threading.Lock()
_q = queue.Queue(maxsize=500)
_worker_started = False
_worker_lock = threading.Lock()
_stats = {"sent": 0, "failed": 0, "dropped": 0}


# ── base64url ───────────────────────────────────────────────


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def ub64u(text):
    text = (text or "").strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def available():
    try:
        import pywebpush  # noqa: F401

        return True
    except Exception:
        return False


def reset_cache():
    global _keys
    with _keys_lock:
        _keys = None


# ── VAPID 키 ────────────────────────────────────────────────


def _generate():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    raw = key.private_numbers().private_value.to_bytes(32, "big")
    pub = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return b64u(pub), b64u(raw)


def public_from_private(priv_b64u):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    value = int.from_bytes(ub64u(priv_b64u), "big")
    key = ec.derive_private_key(value, ec.SECP256R1())
    return b64u(
        key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    )


def ensure_keys(use_cache=True):
    """(public, private) 를 돌려준다. 없으면 만들어 DB 에 저장한다."""
    global _keys
    if use_cache and _keys:
        return _keys
    with _keys_lock:
        if use_cache and _keys:
            return _keys

        env_priv = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
        env_pub = (os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
        if env_priv:
            pub = env_pub or public_from_private(env_priv)
            _keys = (pub, env_priv)
            return _keys

        db.init_db()
        with db.connect() as conn:
            priv = db.get_setting(conn, PRIV_SETTING)
            pub = db.get_setting(conn, PUB_SETTING)
            if not priv or not pub:
                pub, priv = _generate()
                db.set_setting(conn, PRIV_SETTING, priv)
                db.set_setting(conn, PUB_SETTING, pub)
        _keys = (pub, priv)
        return _keys


def public_key():
    return ensure_keys()[0]


# ── 알림 내용 ───────────────────────────────────────────────

_LABEL = {
    "sticker": "이모티콘을 보냈습니다",
    "image": "사진을 보냈습니다",
    "video": "동영상을 보냈습니다",
    "file": "파일을 보냈습니다",
}


def preview(msg_type, text):
    if msg_type in _LABEL:
        return _LABEL[msg_type]
    flat = " ".join((text or "").split())
    return flat[:120] or "새 메시지가 왔어요"


def build_payload(nickname, body, when=None):
    return {
        "title": (nickname or "로톡")[:40],
        "body": (body or "")[:160],
        "tag": "rotalk",
        "url": "/",
        "ts": int(when or time.time()),
    }


# ── 발송 ────────────────────────────────────────────────────


def _subject():
    return (os.environ.get("ROTALK_VAPID_SUBJECT") or DEFAULT_SUBJECT).strip()


def _ensure_worker():
    global _worker_started
    if _worker_started:
        return
    with _worker_lock:
        if _worker_started:
            return
        threading.Thread(target=_loop, name="rotalk-push", daemon=True).start()
        _worker_started = True


def _loop():
    while True:
        job = _q.get()
        try:
            deliver(job)
        except Exception:  # 알림 실패가 채팅을 막지 않는다
            _stats["failed"] += 1
        finally:
            _q.task_done()


def notify_room(room_id, sender_user_id, nickname, msg_type, text):
    """메시지 저장 뒤 호출. 실패해도 조용히 넘어간다."""
    if not available() or not room_id:
        return False
    job = {
        "room_id": room_id,
        "sender": sender_user_id,
        "payload": build_payload(nickname, preview(msg_type, text)),
    }
    _ensure_worker()
    try:
        _q.put_nowait(job)
        return True
    except queue.Full:
        _stats["dropped"] += 1
        return False


def _subscriptions(room_id, sender):
    with db.connect() as conn:
        return conn.execute(
            "SELECT id, endpoint, p256dh, auth FROM push_subscriptions"
            " WHERE room_id = ? AND muted = 0 AND user_id <> ?"
            " ORDER BY created_at ASC LIMIT 50",
            (room_id, sender),
        ).fetchall()


def deliver(job):
    subs = _subscriptions(job["room_id"], job["sender"])
    if not subs:
        return 0
    pub, priv = ensure_keys()
    sent = 0
    for sub in subs:
        outcome = send_one(dict(sub), job["payload"], priv)
        if outcome == "sent":
            sent += 1
    return sent


def send_one(sub, payload, priv=None, capture=None):
    """구독 하나에 푸시. 반환: "sent" | "dropped" | "failed"

    capture(dict) 를 넘기면 실패 사유(status_code·오류 문구)를 담아 준다.
    "왜 알림이 안 오는지" 를 화면에 그대로 보여 주기 위한 통로다.
    """
    from pywebpush import WebPushException, webpush

    if priv is None:
        priv = ensure_keys()[1]
    info = {
        "endpoint": sub["endpoint"],
        "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
    }
    try:
        webpush(
            subscription_info=info,
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=priv,
            vapid_claims={"sub": _subject()},
            ttl=PUSH_TTL,
            timeout=10,
        )
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):
            _forget(sub.get("id"))
            _stats["dropped"] += 1
            _note(capture, "dropped", status, "구독이 만료됐어요 (%s)" % status)
            return "dropped"
        message = "%s %s" % (status or "", str(exc)[:240])
        _record_error(sub.get("id"), message[:240])
        _stats["failed"] += 1
        _note(capture, "failed", status, message)
        return "failed"
    except Exception as exc:  # 네트워크 오류
        _record_error(sub.get("id"), str(exc)[:240])
        _stats["failed"] += 1
        _note(capture, "failed", None, str(exc)[:240])
        return "failed"
    _record_ok(sub.get("id"))
    _stats["sent"] += 1
    _note(capture, "sent", 200, "")
    return "sent"


def _note(capture, status, code, message):
    if capture is None:
        return
    capture["status"] = status
    capture["code"] = code
    capture["error"] = message


def build_test_payload(title=None, body=None):
    """테스트 알림 — 앱이 열려 있어도 상단에 뜨도록 test 표시를 넣는다 (sw.js 가 본다)."""
    payload = build_payload(title or "로톡", body or "테스트 알림이에요. 이 알림이 보이면 알림이 정상 동작해요.")
    payload["test"] = True
    payload["tag"] = "rotalk-test"
    return payload


def send_test(subs, payload=None):
    """지금 이 사용자의 구독(기기)들에 테스트 알림을 **동기로** 보낸다.

    반환: 각 기기의 결과 목록 [{"id", "status", "code", "error"}]
    """
    payload = payload or build_test_payload()
    pub, priv = ensure_keys()
    out = []
    for sub in subs:
        sub = dict(sub)
        capture = {}
        outcome = send_one(sub, payload, priv, capture=capture)
        out.append(
            {
                "id": sub.get("id", ""),
                "status": outcome,
                "code": capture.get("code"),
                "error": capture.get("error", ""),
            }
        )
    return out


def connection_ok():
    """알림 발송에 필요한 것들이 실제로 갖춰졌는지 (진단용)."""
    info = {"pywebpush": False, "vapid": False, "public_key_len": 0, "private_key_len": 0}
    try:
        import pywebpush  # noqa: F401

        info["pywebpush"] = True
    except Exception:
        return info
    try:
        import py_vapid  # noqa: F401

        info["vapid"] = True
    except Exception:
        pass
    try:
        pub, priv = ensure_keys()
        info["public_key_len"] = len(pub or "")
        info["private_key_len"] = len(priv or "")
    except Exception:
        pass
    return info


def _forget(sid):
    if not sid:
        return
    try:
        with db.connect() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE id = ?", (sid,))
    except Exception:
        pass


def _record_ok(sid):
    if not sid:
        return
    try:
        with db.connect() as conn:
            conn.execute(
                "UPDATE push_subscriptions SET last_ok = ?, last_error = '' WHERE id = ?",
                (int(time.time()), sid),
            )
    except Exception:
        pass


def _record_error(sid, message):
    if not sid:
        return
    try:
        with db.connect() as conn:
            conn.execute(
                "UPDATE push_subscriptions SET last_error = ? WHERE id = ?",
                (message, sid),
            )
    except Exception:
        pass


def stats():
    out = dict(_stats)
    out["queued"] = _q.qsize()
    return out


# ── 구독 검증 도우미 ────────────────────────────────────────


def valid_endpoint(endpoint):
    """푸시 서비스 주소는 https 만. 테스트용 loopback http 는 허용."""
    endpoint = (endpoint or "").strip()
    if not endpoint or len(endpoint) > MAX_ENDPOINT:
        return False
    low = endpoint.lower()
    if low.startswith("https://"):
        host = endpoint[8:].split("/", 1)[0].split("?", 1)[0]
        if not host or host == ":" or host.endswith(":"):
            return False
        return "." in host or host.startswith("[") or ":" in host
    for prefix in ("http://127.0.0.1", "http://localhost", "http://[::1]"):
        if low.startswith(prefix) and len(endpoint) > len(prefix):
            return True
    return False


def valid_client_key(value, low=40, high=200):
    value = (value or "").strip()
    return low <= len(value) <= high and bool(value)


def subscription_id(endpoint):
    import hashlib

    return hashlib.sha256((endpoint or "").strip().encode("utf-8")).hexdigest()[:32]
