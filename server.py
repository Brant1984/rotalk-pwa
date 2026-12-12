"""ROtalk(로톡) Android PWA — 독립 실행 백엔드 (v2.1).

피클(Pickle) 없이 단독으로 돌아가는 로톡 서버.
- 자체 세션 토큰 인증 (Authorization: Bearer <token>, localStorage 보관)
- 초대 코드(RO-XXXX)로 방 입장 / 코드 없이 처음 들어오면 새 방 생성
- 1회용 초대 링크(/?invite=<token>) — 만들 때마다 주소가 달라지고 한 번만 쓸 수 있다
- 방 인원수·참여자 목록·읽음 수는 어떤 응답에도 담지 않는다
- DB: DATABASE_URL 이 있으면 PostgreSQL, 없으면 로컬 SQLite (db.py)
- 사진·동영상·파일 조각도 DB(BLOB/BYTEA)에 저장 — 서버가 재시작돼도 남는다
- 새 메시지 Web Push 알림 + 알림 끄기(무음) + 테스트 알림 진단 (push.py)
- 버전 표시 · 자동 업데이트 (/api/version, static/sw.js)

실행:  python3 server.py        (PORT 기본 8080)
"""

import base64
import binascii
import hashlib
import os
import random
import re
import secrets
import string
import time
import uuid

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

import db
import push
import stickers

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = db.data_dir()

# ── 사진·동영상·파일 전송 한도 ───────────────────────────────
# 조각 하나 = 원본 96KB (base64 로 약 128KB). 최대 20MB 까지.
MEDIA_TYPES = ("image", "video", "file")
MAX_MEDIA_BYTES = 20 * 1024 * 1024
CHUNK_MAX_BYTES = 96 * 1024
MAX_CHUNKS = 240  # 20MB / 96KB = 214조각 + 여유
MEDIA_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# 썸네일: 긴 변 720px · JPEG 0.85 — 채팅창(최대 248px, DPR 2 = 496px)에서도 선명하다.
THUMB_MAX_CHARS = 180000
THUMB_BUDGET_CHARS = 540000  # GET /api/messages 한 응답에 담는 썸네일 총량
RESPONSE_MAX_BYTES = 700000  # 응답 본문 여유 한도
NICK_MAX = 20
INVITE_RE = re.compile(r"^RO-[0-9]{4}$")
INVITE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
DEFAULT_COLOR = "#FF7A3D"

APP_VERSION = (os.environ.get("ROTALK_APP_VERSION") or "2.1.0").strip()[:20] or "2.1.0"


def _build_stamp():
    """정적 앱 셸이 바뀌면 함께 바뀌는 짧은 배포 식별자.

    static/index.html · sw.js · manifest 가 바뀌거나 APP_VERSION 이 오르면
    클라이언트가 '새 버전'으로 알아채고 새로고침한다.
    """
    h = hashlib.sha256()
    h.update(APP_VERSION.encode("utf-8"))
    for rel in ("static/index.html", "static/sw.js", "static/manifest.webmanifest"):
        try:
            with open(os.path.join(BASE_DIR, rel), "rb") as f:
                h.update(f.read())
        except OSError:
            pass
    return h.hexdigest()[:8]


APP_BUILD = _build_stamp()

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024  # 조각 업로드 상한 (base64 128KB + 여유)
# Render·Cloudflare 같은 프록시 뒤에서도 request.url_root 가 https://주소/ 로 나오게 한다
# (초대 링크가 http:// 로 만들어져 폰에서 "안전하지 않은 연결" 경고가 뜨는 것을 막는다)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)


# ── 데이터 저장 ──────────────────────────────────────────────


def init_db():
    db.init_db()


def _valid_media_id(mid):
    return bool(mid) and len(mid) == 32 and bool(MEDIA_ID_RE.match(mid))


def _clean_nickname(raw):
    return (raw or "").strip()[:NICK_MAX]


def _clean_color(raw):
    color = (raw or "").strip()
    return color if COLOR_RE.match(color) else DEFAULT_COLOR


# ── 세션 인증 ────────────────────────────────────────────────


def _bearer_token():
    auth = request.headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    token = request.headers.get("X-ROtalk-Token")
    if token:
        return token.strip()
    return (request.cookies.get("rotalk_token") or "").strip()


def _hash_token(token):
    """세션 토큰은 DB에 해시로만 남긴다 (DB가 유출되어도 토큰 재사용 불가)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def current_session(conn):
    """유효한 세션이면 (user_id, room_id, nickname, color) 행을 돌려준다."""
    token = _bearer_token()
    if not token or len(token) > 128:
        return None
    return conn.execute(
        "SELECT s.user_id, u.room_id, u.nickname, u.color"
        " FROM sessions s JOIN users u ON u.user_id = s.user_id"
        " WHERE s.token_hash = ?",
        (_hash_token(token),),
    ).fetchone()


def _unauthorized(message="입장 정보가 없어요. 다시 입장해 주세요."):
    resp = jsonify(ok=False, joined=False, error=message)
    resp.status_code = 401
    return resp


def new_invite(conn, room_id, created_by):
    """초대 코드(RO-XXXX)와 **1회용 링크 토큰**을 함께 발급한다.

    토큰은 부를 때마다 새로 만든 난수(secrets.token_urlsafe(16), 22자)라서
    같은 주소가 두 번 나오지 않고, 한 번 입장에 쓰면 다시 쓸 수 없다.
    반환: (code, token) — 실패하면 (None, None)
    """
    for _ in range(80):
        code = "RO-" + "".join(random.choices(string.digits, k=4))
        exists = conn.execute("SELECT 1 AS one FROM invites WHERE code = ?", (code,)).fetchone()
        if exists:
            continue
        token = secrets.token_urlsafe(16)
        if conn.execute("SELECT 1 AS one FROM invites WHERE token = ?", (token,)).fetchone():
            continue
        # 코드는 한 방에만 묶인다 — 같은 코드로 다른 방에 들어갈 수 없다.
        conn.execute(
            "INSERT INTO invites (code, room_id, created_by, created_at, token, one_time)"
            " VALUES (?, ?, ?, ?, ?, 1)",
            (code, room_id, created_by, int(time.time()), token),
        )
        return code, token
    return None, None


def new_invite_code(conn, room_id, created_by):
    """(호환) 코드만 필요한 곳을 위한 얇은 껍데기."""
    return new_invite(conn, room_id, created_by)[0]


def invite_url_for(token):
    """휴대폰에서 눌러 바로 입장하는 1회용 주소."""
    return request.url_root.rstrip("/") + "/?invite=" + token


def _valid_invite_token(token):
    return bool(token) and bool(INVITE_TOKEN_RE.match(token))


def _consume_invite_token(conn, token, uid, now):
    """1회용 토큰을 **원자적으로** 사용 처리한다 (PostgreSQL/SQLite 공통).

    첫 문장이 곷바로 UPDATE 라서(읽고-쓰기 사이 경합이 없다) 두 기기가 동시에 눌러도
    바뀐 행 수(rowcount)가 1인 쪽만 통과한다.
    반환: (status, room_id)  status: "ok" | "used" | "invalid"
    """
    res = conn.execute(
        "UPDATE invites SET used_at = ?, used_by = ? WHERE token = ? AND used_at IS NULL",
        (now, uid, token),
    )
    if res.rowcount == 1:
        row = conn.execute(
            "SELECT room_id FROM invites WHERE token = ?", (token,)
        ).fetchone()
        return "ok", (row["room_id"] if row else None)
    row = conn.execute("SELECT 1 AS one FROM invites WHERE token = ?", (token,)).fetchone()
    return ("used" if row else "invalid"), None


USED_INVITE_ERROR = "이미 사용된 초대 링크예요. 새 링크를 받아 주세요"
BAD_INVITE_ERROR = "초대 링크를 찾을 수 없어요. 새 링크를 받아 주세요"


def _cleanup_stale_media(conn):
    """하루 넘게 완료되지 않은 업로드 조각을 정리한다 (한 번에 최대 20건)."""
    cutoff = int(time.time()) - 86400
    rows = conn.execute(
        "SELECT id FROM media WHERE ready = 0 AND created_at < ?"
        " ORDER BY created_at ASC LIMIT 20",
        (cutoff,),
    ).fetchall()
    for r in rows:
        conn.execute("DELETE FROM media_chunks WHERE media_id = ?", (r["id"],))
        conn.execute("DELETE FROM media WHERE id = ?", (r["id"],))


# ── 앱 셸 / PWA / 버전 ──────────────────────────────────────


@app.get("/")
def index():
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/manifest.webmanifest")
def manifest():
    resp = send_from_directory(
        os.path.join(BASE_DIR, "static"), "manifest.webmanifest"
    )
    resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), "sw.js")
    resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/api/version")
def api_version():
    resp = jsonify(
        ok=True,
        app="ROtalk",
        version=APP_VERSION,
        build=APP_BUILD,
        storage=db.storage_kind(),
        push=push.available(),
        released="2026-12-12",
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/load")
def load():
    # 정적 값만 — 이모티콘 카탈로그는 스토어/트레이를 열 때 따로 부른다.
    return jsonify(
        room_name="ROtalk",
        short_name="로톡",
        version=APP_VERSION,
        build=APP_BUILD,
        storage=db.storage_kind(),
        push=push.available(),
        poll_ms=1500,
        poll_ms_hidden=5000,
    )


@app.get("/api/healthz")
def healthz():
    try:
        init_db()
        with db.connect() as conn:
            conn.execute("SELECT 1 AS one").fetchone()
    except Exception:
        return (
            jsonify(ok=False, version=APP_VERSION, build=APP_BUILD, storage=db.storage_kind()),
            503,
        )
    return jsonify(ok=True, version=APP_VERSION, build=APP_BUILD, storage=db.storage_kind())


# ── 입장 / 세션 ──────────────────────────────────────────────


@app.post("/api/session")
@app.post("/api/enter")
def create_session():
    """초대 코드(선택) · 1회용 초대 토큰(선택) + 닉네임 + 말풍선 색으로 입장한다.

    초대가 없으면 새 방을 만들고, 그 방의 첫 초대 코드·1회용 링크를 함께 돌려준다.
    응답에는 방 인원수나 참여자 목록이 절대 들어가지 않는다.
    """
    init_db()
    data = request.get_json(silent=True) or {}
    nickname = _clean_nickname(data.get("nickname"))
    color = _clean_color(data.get("color"))
    raw_code = (data.get("invite_code") or "").strip().upper().replace(" ", "")
    invite_token = (data.get("invite_token") or "").strip()
    if not nickname:
        return jsonify(ok=False, error="닉네임을 입력해 주세요."), 400

    now = int(time.time())

    # ── 1회용 초대 링크로 입장 ─────────────────────────────
    if invite_token:
        if not _valid_invite_token(invite_token):
            return jsonify(ok=False, error=BAD_INVITE_ERROR, reason="invalid"), 404
        uid = uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        with db.connect() as conn:
            status, room_id = _consume_invite_token(conn, invite_token, uid, now)
            if status == "used":
                return jsonify(ok=False, error=USED_INVITE_ERROR, reason="used"), 410
            if status != "ok" or not room_id:
                return jsonify(ok=False, error=BAD_INVITE_ERROR, reason="invalid"), 404
            conn.execute(
                "INSERT INTO users (user_id, room_id, nickname, color, joined_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (uid, room_id, nickname, color, now),
            )
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at) VALUES (?, ?, ?)",
                (_hash_token(token), uid, now),
            )
        resp = jsonify(
            ok=True,
            token=token,
            nickname=nickname,
            color=color,
            invite_code=None,
            new_room=False,
            invite_used=True,
        )
        resp.set_cookie(
            "rotalk_token", token, max_age=400 * 86400, httponly=True, samesite="Lax"
        )
        return resp

    # ── 초대 코드(RO-XXXX) 또는 새 방 ────────────────────
    uid = uuid.uuid4().hex
    token = secrets.token_urlsafe(32)
    new_code = None
    new_token = None
    with db.connect() as conn:
        invite_code = None
        if raw_code:
            if not INVITE_RE.match(raw_code):
                return jsonify(ok=False, error="초대 코드는 RO-1234 형식이에요."), 400
            row = conn.execute(
                "SELECT room_id FROM invites WHERE code = ?", (raw_code,)
            ).fetchone()
            if not row:
                return (
                    jsonify(ok=False, error="초대 코드를 찾을 수 없어요. 다시 확인해 주세요."),
                    404,
                )
            room_id = row["room_id"]
        else:
            room_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO rooms (id, created_at) VALUES (?, ?)", (room_id, now)
            )
        conn.execute(
            "INSERT INTO users (user_id, room_id, nickname, color, joined_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (uid, room_id, nickname, color, now),
        )
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at) VALUES (?, ?, ?)",
            (_hash_token(token), uid, now),
        )
        if not raw_code:
            new_code, new_token = new_invite(conn, room_id, uid)
            invite_code = new_code

    resp = jsonify(
        ok=True,
        token=token,
        nickname=nickname,
        color=color,
        invite_code=invite_code,
        invite_token=new_token,
        invite_url=invite_url_for(new_token) if new_token else None,
        new_room=bool(invite_code),
    )
    resp.set_cookie(
        "rotalk_token", token, max_age=400 * 86400, httponly=True, samesite="Lax"
    )
    return resp


@app.get("/api/me")
def me():
    init_db()
    with db.connect() as conn:
        sess = current_session(conn)
    if not sess:
        return _unauthorized()
    return jsonify(
        ok=True,
        joined=True,
        nickname=sess["nickname"],
        color=sess["color"],
    )


@app.post("/api/join")
def update_profile():
    """닉네임·말풍선 색 변경. (아직 입장 전 + invite_token 이면 초대 링크로 입장)"""
    init_db()
    data = request.get_json(silent=True) or {}
    nickname = _clean_nickname(data.get("nickname"))
    color = _clean_color(data.get("color"))
    if not nickname:
        return jsonify(ok=False, error="닉네임을 입력해 주세요."), 400
    if (data.get("invite_token") or "").strip():
        with db.connect() as conn:
            sess = current_session(conn)
        if not sess:
            return create_session()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "UPDATE users SET nickname = ?, color = ? WHERE user_id = ?",
            (nickname, color, sess["user_id"]),
        )
    return jsonify(ok=True, nickname=nickname, color=color)


@app.post("/api/logout")
def logout():
    init_db()
    token = _bearer_token()
    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    if token:
        with db.connect() as conn:
            digest = _hash_token(token)
            row = conn.execute(
                "SELECT user_id FROM sessions WHERE token_hash = ?", (digest,)
            ).fetchone()
            if row:
                # 이 기기의 알림 구독도 함께 정리한다
                if endpoint:
                    conn.execute(
                        "DELETE FROM push_subscriptions WHERE user_id = ? AND id = ?",
                        (row["user_id"], push.subscription_id(endpoint)),
                    )
                else:
                    conn.execute(
                        "DELETE FROM push_subscriptions WHERE user_id = ?",
                        (row["user_id"],),
                    )
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
    resp = jsonify(ok=True)
    resp.delete_cookie("rotalk_token")
    return resp


@app.post("/api/invite")
def create_invite():
    """방에 입장한 누구나 새 초대 코드 + **1회용 초대 링크**를 발급할 수 있다."""
    init_db()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        code, token = new_invite(conn, sess["room_id"], sess["user_id"])
    if not code or not token:
        return jsonify(ok=False, error="초대 링크를 만들지 못했어요. 잠시 후 다시요."), 500
    return jsonify(
        ok=True,
        code=code,
        token=token,
        invite_url=invite_url_for(token),
        one_time=True,
    )


@app.get("/api/invite/check")
def check_invite():
    """1회용 초대 링크가 아직 쓸 수 있는지 확인한다.

    로그인 전에 부르는 API 이므로 **방 이름·인원·참여자 같은 정보는 절대 돌려주지 않는다.**
    """
    init_db()
    token = (request.args.get("token") or "").strip()
    if not _valid_invite_token(token):
        return jsonify(ok=True, valid=False, reason="invalid", one_time=True)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT used_at FROM invites WHERE token = ?", (token,)
        ).fetchone()
    if not row:
        return jsonify(ok=True, valid=False, reason="invalid", one_time=True)
    if row["used_at"] is not None:
        return jsonify(ok=True, valid=False, reason="used", one_time=True)
    return jsonify(ok=True, valid=True, one_time=True)


# ── 메시지 ───────────────────────────────────────────────────


def _message_json(row, uid):
    msg = {
        "id": row["id"],
        "nickname": row["nickname"],
        "color": row["color"],
        "text": row["text"],
        "created_at": row["created_at"],
        "is_mine": (row["user_id"] == uid),
    }
    mt = row["msg_type"] or "text"
    if mt == "sticker" and row["sticker_id"]:
        msg["msg_type"] = "sticker"
        msg["sticker_id"] = row["sticker_id"]
    elif mt in MEDIA_TYPES and row["media_id"]:
        msg["msg_type"] = mt
        msg["media_id"] = row["media_id"]
        msg["media_name"] = row["media_name"]
        msg["media_mime"] = row["media_mime"]
        msg["media_size"] = row["media_size"]
        msg["media_chunks"] = row["media_chunks"]
        msg["thumb"] = row["thumb"]
    return msg


def _response_bytes(msgs):
    import json as _json

    return len(_json.dumps({"messages": msgs}, ensure_ascii=False).encode("utf-8"))


def _fit_response(msgs):
    """응답 한도: 썸네일을 최신 것부터 예산 안에서만 싣고, 넘치면 오래된 것부터 덜어낸다."""
    used = 0
    for m in reversed(msgs):
        t = m.get("thumb") or ""
        if not t:
            continue
        if used + len(t) <= THUMB_BUDGET_CHARS:
            used += len(t)
        else:
            m["thumb"] = ""
    while msgs and _response_bytes(msgs) > RESPONSE_MAX_BYTES:
        dropped = False
        for m in msgs:
            if m.get("thumb"):
                m["thumb"] = ""
                dropped = True
                break
        if not dropped:
            msgs.pop(0)
    return msgs


MSG_COLS = (
    "id, user_id, nickname, color, text, created_at, msg_type, sticker_id,"
    " media_id, media_name, media_mime, media_size, media_chunks, thumb"
)


@app.get("/api/messages")
def get_messages():
    init_db()
    after_id = request.args.get("after_id", default=0, type=int) or 0
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        if after_id > 0:
            rows = conn.execute(
                "SELECT " + MSG_COLS + " FROM messages WHERE room_id = ? AND id > ?"
                " ORDER BY id ASC LIMIT 100",
                (sess["room_id"], after_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT " + MSG_COLS + " FROM messages WHERE room_id = ?"
                " ORDER BY id DESC LIMIT 80",
                (sess["room_id"],),
            ).fetchall()
            rows = list(reversed(rows))
        uid = sess["user_id"]
    return jsonify(messages=_fit_response([_message_json(r, uid) for r in rows]))


@app.post("/api/messages")
def post_message():
    init_db()
    data = request.get_json(silent=True) or {}
    raw_type = (data.get("msg_type") or "text").strip()
    sticker_id = ""
    media = None
    thumb = ""

    if raw_type == "sticker":
        msg_type = "sticker"
        sticker_id = (data.get("sticker_id") or "").strip()[:40]
        if not stickers.is_valid_sticker(sticker_id):
            return jsonify(ok=False, error="알 수 없는 이모티콘이에요."), 400
        text = ""
    elif raw_type in MEDIA_TYPES:
        msg_type = raw_type
        text = (data.get("text") or "").strip()[:300]
        mid = (data.get("media_id") or "").strip()
        if not _valid_media_id(mid):
            return jsonify(ok=False, error="첨부 정보가 올바르지 않아요."), 400
        thumb = data.get("thumb") or ""
        if (
            not isinstance(thumb, str)
            or not thumb.startswith("data:image/")
            or len(thumb) > THUMB_MAX_CHARS
        ):
            thumb = ""
        with db.connect() as conn:
            sess = current_session(conn)
            if not sess:
                return _unauthorized()
            media = conn.execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
        if (
            not media
            or media["user_id"] != sess["user_id"]
            or media["room_id"] != sess["room_id"]
            or not media["ready"]
            or media["media_type"] != msg_type
        ):
            return jsonify(ok=False, error="업로드가 끝난 파일만 보낼 수 있어요."), 400
    else:
        msg_type = "text"
        text = (data.get("text") or "").strip()[:1000]
        if not text:
            return jsonify(ok=False, error="메시지를 입력해 주세요."), 400

    now = int(time.time())
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        msg_id = db.insert_id(
            conn,
            "INSERT INTO messages (room_id, user_id, nickname, color, text, msg_type,"
            " sticker_id, media_id, media_name, media_mime, media_size, media_chunks,"
            " thumb, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sess["room_id"],
                sess["user_id"],
                sess["nickname"],
                sess["color"],
                text,
                msg_type,
                sticker_id,
                media["id"] if media else "",
                media["file_name"] if media else "",
                media["mime_type"] if media else "",
                media["total_size"] if media else 0,
                media["total_chunks"] if media else 0,
                thumb,
                now,
            ),
        )
        row = conn.execute(
            "SELECT " + MSG_COLS + " FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
        uid = sess["user_id"]
        room_id = sess["room_id"]
        nickname = sess["nickname"]

    # 보낸 사람을 뺀 그 방의 알림 켜진 기기로 백그라운드 푸시 (응답은 기다리지 않는다)
    push.notify_room(room_id, uid, nickname, msg_type, text)

    return jsonify(ok=True, message=_message_json(row, uid))


# ── 사진·동영상·파일 (조각 업로드/다운로드) ───────────────────


@app.post("/api/media/init")
def media_init():
    init_db()
    data = request.get_json(silent=True) or {}
    mt = (data.get("media_type") or "").strip()
    if mt not in MEDIA_TYPES:
        return jsonify(ok=False, error="보낼 수 없는 형식이에요."), 400
    try:
        total_size = int(data.get("total_size") or 0)
        total_chunks = int(data.get("total_chunks") or 0)
    except (TypeError, ValueError):
        return jsonify(ok=False, error="파일 크기 정보가 올바르지 않아요."), 400
    if total_size <= 0:
        return jsonify(ok=False, error="빈 파일은 보낼 수 없어요."), 400
    if total_size > MAX_MEDIA_BYTES:
        return jsonify(ok=False, error="사진·동영상·파일은 20MB까지 보낼 수 있어요."), 400
    if total_chunks < 1 or total_chunks > MAX_CHUNKS:
        return jsonify(ok=False, error="파일이 너무 크거나 조각 수가 올바르지 않아요."), 400

    raw_name = (data.get("file_name") or "").strip().replace("\\", "/")
    name = os.path.basename(raw_name)[:120] or "첨부파일"
    mime = (data.get("mime_type") or "").strip()[:80] or "application/octet-stream"
    mid = uuid.uuid4().hex

    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        _cleanup_stale_media(conn)
        conn.execute(
            "INSERT INTO media (id, room_id, user_id, media_type, file_name, mime_type,"
            " total_size, total_chunks, created_at, ready)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                mid,
                sess["room_id"],
                sess["user_id"],
                mt,
                name,
                mime,
                total_size,
                total_chunks,
                int(time.time()),
            ),
        )
    return jsonify(
        ok=True, media_id=mid, total_chunks=total_chunks, chunk_size=CHUNK_MAX_BYTES
    )


@app.post("/api/media/chunk")
def media_chunk_upload():
    init_db()
    data = request.get_json(silent=True) or {}
    mid = (data.get("media_id") or "").strip()
    if not _valid_media_id(mid):
        return jsonify(ok=False, error="업로드 정보가 올바르지 않아요."), 400
    try:
        idx = int(data.get("index"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="조각 번호가 올바르지 않아요."), 400
    b64 = data.get("data") or ""
    if not isinstance(b64, str) or not b64:
        return jsonify(ok=False, error="빈 조각은 올릴 수 없어요."), 400

    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        row = conn.execute(
            "SELECT user_id, room_id, total_chunks FROM media WHERE id = ?", (mid,)
        ).fetchone()
        if (
            not row
            or row["user_id"] != sess["user_id"]
            or row["room_id"] != sess["room_id"]
        ):
            return jsonify(ok=False, error="업로드 정보를 찾을 수 없어요."), 404
        if idx < 0 or idx >= row["total_chunks"]:
            return jsonify(ok=False, error="조각 번호가 범위를 벗어났어요."), 400
        try:
            raw = base64.b64decode(b64, validate=False)
        except (ValueError, binascii.Error):
            return jsonify(ok=False, error="조각을 읽지 못했어요."), 400
        if not raw:
            return jsonify(ok=False, error="빈 조각은 올릴 수 없어요."), 400
        if len(raw) > CHUNK_MAX_BYTES:
            return jsonify(ok=False, error="조각이 너무 커요."), 413
        # 조각 데이터는 DB(BLOB/BYTEA)에 넣는다 — 재시작해도 사라지지 않는다.
        conn.execute(
            "INSERT INTO media_chunks (media_id, idx, size, data) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (media_id, idx) DO UPDATE SET size = excluded.size,"
            " data = excluded.data",
            (mid, idx, len(raw), raw),
        )
    return jsonify(ok=True, index=idx, size=len(raw))


@app.post("/api/media/complete")
def media_complete():
    init_db()
    data = request.get_json(silent=True) or {}
    mid = (data.get("media_id") or "").strip()
    if not _valid_media_id(mid):
        return jsonify(ok=False, error="업로드 정보가 올바르지 않아요."), 400

    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        row = conn.execute("SELECT * FROM media WHERE id = ?", (mid,)).fetchone()
        if (
            not row
            or row["user_id"] != sess["user_id"]
            or row["room_id"] != sess["room_id"]
        ):
            return jsonify(ok=False, error="업로드 정보를 찾을 수 없어요."), 404
        if row["ready"]:
            return jsonify(
                ok=True,
                media_id=mid,
                total_size=row["total_size"],
                total_chunks=row["total_chunks"],
            )
        agg = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total"
            " FROM media_chunks WHERE media_id = ?",
            (mid,),
        ).fetchone()
        got_chunks = int(agg["n"] or 0)
        got_total = int(agg["total"] or 0)
        if got_chunks != row["total_chunks"]:
            return (
                jsonify(
                    ok=False,
                    error="아직 다 올라오지 않았어요. (%d/%d 조각)"
                    % (got_chunks, row["total_chunks"]),
                    received=got_chunks,
                    total_chunks=row["total_chunks"],
                ),
                400,
            )
        if got_total != row["total_size"]:
            conn.execute("DELETE FROM media_chunks WHERE media_id = ?", (mid,))
            conn.execute("DELETE FROM media WHERE id = ?", (mid,))
            return jsonify(ok=False, error="파일이 손상됐어요. 다시 올려 주세요."), 400
        conn.execute("UPDATE media SET ready = 1 WHERE id = ?", (mid,))

    return jsonify(
        ok=True, media_id=mid, total_size=got_total, total_chunks=row["total_chunks"]
    )


@app.get("/api/media/<media_id>/chunk/<int:idx>")
def media_chunk_get(media_id, idx):
    # 조각 하나(최대 96KB)씩 내려주고, 브라우저가 Blob으로 이어 붙인다.
    if not _valid_media_id(media_id):
        abort(404)
    init_db()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        row = conn.execute(
            "SELECT room_id, total_chunks FROM media WHERE id = ?", (media_id,)
        ).fetchone()
        if not row or row["room_id"] != sess["room_id"]:
            abort(404)
        if idx < 0 or idx >= row["total_chunks"]:
            abort(404)
        chunk = conn.execute(
            "SELECT data FROM media_chunks WHERE media_id = ? AND idx = ?",
            (media_id, idx),
        ).fetchone()
    if not chunk or chunk["data"] is None:
        abort(404)
    data = chunk["data"]
    if not isinstance(data, (bytes, bytearray)):
        data = bytes(data)
    resp = Response(bytes(data), mimetype="application/octet-stream")
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


# ── 이모티콘 스토어 ──────────────────────────────────────────


@app.get("/api/stickers/packs")
def sticker_packs():
    # 작가·작품 정보만 (약 1KB). 그림은 stickers_img/ 정적 WebP 로 따로 받는다.
    cat = stickers.catalog()
    cat["ok"] = True
    return jsonify(cat)


def _img_path(pack_key, expr_key):
    name = "%s_%s.webp" % (pack_key, expr_key)
    p = os.path.join(BASE_DIR, "static", "stickers_img", name)
    return p if os.path.isfile(p) else None


@app.get("/api/stickers/img/<pack>/<expr>")
def sticker_img(pack, expr):
    # 손그림 일러스트 1컷(256×256 투명 WebP, 10~18KB)을 그대로 내려준다.
    if not stickers.has_image(pack, expr):
        abort(404)
    path = _img_path(pack, expr)
    if not path:
        abort(404)
    resp = send_file(path, mimetype="image/webp", conditional=False, max_age=31536000)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


def my_pack_keys(conn, uid):
    rows = conn.execute(
        "SELECT pack_key FROM user_stickers WHERE user_id = ? ORDER BY added_at ASC",
        (uid,),
    ).fetchall()
    return [r["pack_key"] for r in rows if stickers.is_valid_pack(r["pack_key"])]


@app.get("/api/stickers/mine")
def sticker_mine():
    init_db()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        return jsonify(ok=True, packs=my_pack_keys(conn, sess["user_id"]))


@app.post("/api/stickers/grab")
def sticker_grab():
    init_db()
    data = request.get_json(silent=True) or {}
    key = (data.get("key") or "").strip()[:40]
    if not stickers.is_valid_pack(key):
        return jsonify(ok=False, error="알 수 없는 이모티콘 세트예요."), 400
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "INSERT INTO user_stickers (user_id, pack_key, added_at) VALUES (?, ?, ?)"
            " ON CONFLICT (user_id, pack_key) DO NOTHING",
            (sess["user_id"], key, int(time.time())),
        )
        return jsonify(ok=True, packs=my_pack_keys(conn, sess["user_id"]))


@app.post("/api/stickers/drop")
def sticker_drop():
    init_db()
    data = request.get_json(silent=True) or {}
    key = (data.get("key") or "").strip()[:40]
    if not stickers.is_valid_pack(key):
        return jsonify(ok=False, error="알 수 없는 이모티콘 세트예요."), 400
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "DELETE FROM user_stickers WHERE user_id = ? AND pack_key = ?",
            (sess["user_id"], key),
        )
        return jsonify(ok=True, packs=my_pack_keys(conn, sess["user_id"]))


# ── 새 메시지 알림 (Web Push) ───────────────────────────────


def _push_rows(conn, uid, room_id):
    return conn.execute(
        "SELECT id, muted FROM push_subscriptions WHERE user_id = ? AND room_id = ?",
        (uid, room_id),
    ).fetchall()


def _push_state(rows):
    subscribed = bool(rows)
    muted = subscribed and all(int(r["muted"]) for r in rows)
    return subscribed, muted


@app.get("/api/push/key")
def push_key():
    init_db()
    if not push.available():
        return jsonify(ok=False, error="이 서버에서는 알림을 켤 수 없어요."), 503
    with db.connect() as conn:
        if not current_session(conn):
            return _unauthorized()
    return jsonify(ok=True, public_key=push.public_key(), version=APP_VERSION)


@app.get("/api/push/status")
def push_status():
    init_db()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        rows = _push_rows(conn, sess["user_id"], sess["room_id"])
    subscribed, muted = _push_state(rows)
    return jsonify(ok=True, subscribed=subscribed, muted=muted)


@app.post("/api/push/subscribe")
def push_subscribe():
    """브라우저 구독(PushSubscription)을 이 사용자·방에 묶어 저장한다."""
    init_db()
    if not push.available():
        return jsonify(ok=False, error="이 서버에서는 알림을 켤 수 없어요."), 503
    data = request.get_json(silent=True) or {}
    sub = data.get("subscription") if isinstance(data.get("subscription"), dict) else data
    endpoint = (sub.get("endpoint") or "").strip()
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    p256dh = (keys.get("p256dh") or "").strip()
    auth = (keys.get("auth") or "").strip()

    now = int(time.time())
    sid = push.subscription_id(endpoint)
    muted = 1 if data.get("muted") else 0
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        if not push.valid_endpoint(endpoint):
            return jsonify(ok=False, error="알림 주소가 올바르지 않아요."), 400
        if not push.valid_client_key(p256dh, 60, 200) or not push.valid_client_key(auth, 8, 80):
            return jsonify(ok=False, error="알림 키가 올바르지 않아요."), 400
        conn.execute(
            "INSERT INTO push_subscriptions (id, user_id, room_id, endpoint, p256dh,"
            " auth, muted, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET user_id = excluded.user_id,"
            " room_id = excluded.room_id, p256dh = excluded.p256dh,"
            " auth = excluded.auth, muted = excluded.muted,"
            " updated_at = excluded.updated_at",
            (
                sid,
                sess["user_id"],
                sess["room_id"],
                endpoint,
                p256dh,
                auth,
                muted,
                now,
                now,
            ),
        )
    return jsonify(ok=True, subscribed=True, muted=bool(muted))


@app.post("/api/push/mute")
def push_mute():
    """알림 끄기(무음) / 켜기. 구독은 그대로 두고 muted 만 바꾼다."""
    init_db()
    data = request.get_json(silent=True) or {}
    muted = bool(data.get("muted", True))
    now = int(time.time())
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "UPDATE push_subscriptions SET muted = ?, updated_at = ?"
            " WHERE user_id = ? AND room_id = ?",
            (1 if muted else 0, now, sess["user_id"], sess["room_id"]),
        )
        rows = _push_rows(conn, sess["user_id"], sess["room_id"])
    subscribed, is_muted = _push_state(rows)
    return jsonify(ok=True, subscribed=subscribed, muted=is_muted)


@app.post("/api/push/test")
def push_test():
    """지금 이 사용자의 기기로 **테스트 알림을 바로 보내고 결과를 돌려준다**.

    - 알림이 안 오는 이유를 화면에서 바로 볼 수 있게 실패 사유(last_error)를 담는다.
    - 구독이 없으면 무엇을 해야 하는지 알려 준다.
    """
    init_db()
    if not push.available():
        return (
            jsonify(
                ok=False,
                sent=0,
                failed=0,
                error="이 서버에서는 알림을 보낼 수 없어요 (pywebpush 없음).",
            ),
            503,
        )
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        rows = conn.execute(
            "SELECT id, endpoint, p256dh, auth, muted, last_ok, last_error"
            " FROM push_subscriptions WHERE user_id = ? AND room_id = ?"
            " ORDER BY created_at ASC",
            (sess["user_id"], sess["room_id"]),
        ).fetchall()
    if not rows:
        return (
            jsonify(
                ok=False,
                sent=0,
                failed=0,
                subscribed=False,
                error="이 기기에 알림이 등록되어 있지 않아요. 알림을 껐다가 다시 켜 주세요.",
            ),
            400,
        )

    results = push.send_test([dict(r) for r in rows])
    sent = sum(1 for r in results if r["status"] == "sent")
    failed = sum(1 for r in results if r["status"] == "failed")
    dropped = sum(1 for r in results if r["status"] == "dropped")
    first_error = next((r["error"] for r in results if r["error"]), "")
    error = ""
    if not sent:
        if dropped and not failed:
            error = "이 기기의 알림 구독이 만료됐어요. 알림을 껐다가 다시 켜 주세요. (%s)" % (first_error or "dropped")
        else:
            error = "알림 발송에 실패했어요: " + (first_error or "알 수 없는 오류")
    return jsonify(
        ok=sent > 0,
        test=True,
        sent=sent,
        failed=failed,
        dropped=dropped,
        error=error,
        results=results,
        service=push.connection_ok(),
    )


@app.post("/api/push/unsubscribe")
def push_unsubscribe():
    init_db()
    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    with db.connect() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        if endpoint:
            conn.execute(
                "DELETE FROM push_subscriptions WHERE user_id = ? AND id = ?",
                (sess["user_id"], push.subscription_id(endpoint)),
            )
        else:
            conn.execute(
                "DELETE FROM push_subscriptions WHERE user_id = ? AND room_id = ?",
                (sess["user_id"], sess["room_id"]),
            )
        rows = _push_rows(conn, sess["user_id"], sess["room_id"])
    subscribed, muted = _push_state(rows)
    return jsonify(ok=True, subscribed=subscribed, muted=muted)


# ── 오류 응답 ────────────────────────────────────────────────


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="없는 주소예요."), 404
    return ("찾을 수 없어요 (404)", 404, {"Content-Type": "text/plain; charset=utf-8"})


@app.errorhandler(413)
def too_large(_e):
    return jsonify(ok=False, error="요청이 너무 커요. 파일을 조각으로 나눠 보내 주세요."), 413


@app.errorhandler(db.DBError)
def db_error(exc):
    app.logger.warning("DB 오류: %s", exc)
    return (
        jsonify(ok=False, error="데이터베이스에 연결하지 못했어요. 잠시 후 다시 시도해 주세요."),
        503,
    )


@app.errorhandler(500)
def server_error(_e):
    return jsonify(ok=False, error="서버에 문제가 생겼어요. 잠시 후 다시 시도해 주세요."), 500


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    if request.path == "/" or request.path.endswith(".html"):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


try:
    init_db()
except Exception as exc:  # DB 가 아직 안 뜬 경우 — 첫 요청에서 다시 시도한다
    app.logger.warning("DB 초기화 보류: %s", exc)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    print(
        "ROtalk PWA v%s (%s) running on http://%s:%d  (storage: %s)"
        % (APP_VERSION, APP_BUILD, host, port, db.storage_kind())
    )
    app.run(host=host, port=port, threaded=True, debug=False)
