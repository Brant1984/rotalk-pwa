"""ROtalk(로톡) Android PWA — 독립 실행 백엔드.

피클(Pickle) 없이 단독으로 돌아가는 로톡 서버.
- 자체 세션 토큰 인증 (Authorization: Bearer <token>, localStorage 보관)
- 초대 코드(RO-XXXX)로 방 입장 / 코드 없이 처음 들어오면 새 방 생성
- 방 인원수·참여자 목록·읽음 수는 어떤 응답에도 담지 않는다
- SQLite + 로컬 data/ 폴더만 사용 (외부 DB 불필요)

실행:  python3 server.py        (PORT 기본 8080)
"""

import base64
import binascii
import hashlib
import os
import random
import re
import secrets
import sqlite3
import string
import time
import uuid

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import stickers

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(BASE_DIR, "data")

# ── 사진·동영상·파일 전송 한도 ───────────────────────────────
# 조각 하나 = 원본 96KB (base64 로 약 128KB). 최대 20MB 까지.
MEDIA_TYPES = ("image", "video", "file")
MAX_MEDIA_BYTES = 20 * 1024 * 1024
CHUNK_MAX_BYTES = 96 * 1024
MAX_CHUNKS = 240  # 20MB / 96KB = 214조각 + 여유
MEDIA_ID_RE = re.compile(r"^[0-9a-f]{32}$")
THUMB_MAX_CHARS = 12000
THUMB_BUDGET_CHARS = 120000  # GET /api/messages 한 응답에 담는 썸네일 총량
RESPONSE_MAX_BYTES = 185000  # 응답 본문 여유 한도
NICK_MAX = 20
INVITE_RE = re.compile(r"^RO-[0-9]{4}$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
DEFAULT_COLOR = "#FF7A3D"
APP_VERSION = "1.0.0"

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024  # 조각 업로드 상한 (base64 128KB + 여유)


# ── 데이터 저장 ──────────────────────────────────────────────


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def media_root():
    root = os.path.join(DATA_DIR, "media")
    os.makedirs(root, exist_ok=True)
    return root


def media_dir(mid):
    return os.path.join(media_root(), mid)


def get_db_path():
    return os.path.join(DATA_DIR, "rotalk.db")


def get_db():
    conn = sqlite3.connect(get_db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _columns(conn, table):
    return {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def init_db():
    ensure_data_dir()
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rooms (
                id TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                nickname TEXT NOT NULL,
                color TEXT NOT NULL,
                joined_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        # 이전 스키마(평문 token)로 만든 DB는 세션만 비우고 새 구조로 바꾼다.
        sess_cols = _columns(conn, "sessions")
        if "token_hash" not in sess_cols:
            conn.execute("DROP TABLE IF EXISTS sessions")
            conn.execute(
                """
                CREATE TABLE sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invites (
                code TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                nickname TEXT NOT NULL,
                color TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        cols = _columns(conn, "messages")
        if "msg_type" not in cols:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN msg_type TEXT NOT NULL DEFAULT 'text'"
            )
        if "sticker_id" not in cols:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN sticker_id TEXT NOT NULL DEFAULT ''"
            )
        media_cols = {
            "media_id": "TEXT NOT NULL DEFAULT ''",
            "media_name": "TEXT NOT NULL DEFAULT ''",
            "media_mime": "TEXT NOT NULL DEFAULT ''",
            "media_size": "INTEGER NOT NULL DEFAULT 0",
            "media_chunks": "INTEGER NOT NULL DEFAULT 0",
            "thumb": "TEXT NOT NULL DEFAULT ''",
        }
        for name, decl in media_cols.items():
            if name not in cols:
                conn.execute("ALTER TABLE messages ADD COLUMN %s %s" % (name, decl))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS media (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                media_type TEXT NOT NULL,
                file_name TEXT NOT NULL DEFAULT '',
                mime_type TEXT NOT NULL DEFAULT '',
                total_size INTEGER NOT NULL DEFAULT 0,
                total_chunks INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                ready INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_stickers (
                user_id TEXT NOT NULL,
                pack_key TEXT NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (user_id, pack_key)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_room_id ON messages(room_id, id)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_invites_room ON invites(room_id)")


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
    row = conn.execute(
        "SELECT s.user_id, u.room_id, u.nickname, u.color"
        " FROM sessions s JOIN users u ON u.user_id = s.user_id"
        " WHERE s.token_hash = ?",
        (_hash_token(token),),
    ).fetchone()
    return row


def _unauthorized(message="입장 정보가 없어요. 다시 입장해 주세요."):
    resp = jsonify(ok=False, joined=False, error=message)
    resp.status_code = 401
    return resp


def new_invite_code(conn, room_id, created_by):
    for _ in range(80):
        code = "RO-" + "".join(random.choices(string.digits, k=4))
        exists = conn.execute(
            "SELECT 1 FROM invites WHERE code = ?", (code,)
        ).fetchone()
        if not exists:
            # 코드는 한 방에만 묶인다 — 같은 코드로 다른 방에 들어갈 수 없다.
            conn.execute(
                "INSERT INTO invites (code, room_id, created_by, created_at)"
                " VALUES (?, ?, ?, ?)",
                (code, room_id, created_by, int(time.time())),
            )
            return code
    return None


def _cleanup_stale_media(conn):
    """하루 넘게 완료되지 않은 업로드 조각을 정리한다 (한 번에 최대 20건)."""
    cutoff = int(time.time()) - 86400
    rows = conn.execute(
        "SELECT id FROM media WHERE ready = 0 AND created_at < ?"
        " ORDER BY created_at ASC LIMIT 20",
        (cutoff,),
    ).fetchall()
    for r in rows:
        _remove_media_dir(r["id"])
        conn.execute("DELETE FROM media WHERE id = ?", (r["id"],))


def _remove_media_dir(mid):
    try:
        d = media_dir(mid)
        if os.path.isdir(d):
            for f in os.listdir(d):
                try:
                    os.remove(os.path.join(d, f))
                except OSError:
                    pass
            os.rmdir(d)
    except OSError:
        pass


def _valid_media_id(mid):
    return bool(mid) and len(mid) == 32 and bool(MEDIA_ID_RE.match(mid))


def _clean_nickname(raw):
    return (raw or "").strip()[:NICK_MAX]


def _clean_color(raw):
    color = (raw or "").strip()
    return color if COLOR_RE.match(color) else DEFAULT_COLOR


# ── 앱 셸 / PWA ─────────────────────────────────────────────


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


@app.get("/api/load")
def load():
    # 정적 값만 — 이모티콘 카탈로그는 스토어/트레이를 열 때 따로 부른다.
    return jsonify(
        room_name="ROtalk",
        short_name="로톡",
        version=APP_VERSION,
        poll_ms=1500,
        poll_ms_hidden=5000,
    )


@app.get("/api/healthz")
def healthz():
    return jsonify(ok=True, version=APP_VERSION)


# ── 입장 / 세션 ──────────────────────────────────────────────


@app.post("/api/session")
def create_session():
    """초대 코드(선택) + 닉네임 + 말풍선 색으로 입장한다.

    초대 코드가 없으면 새 방을 만들고, 그 방의 첫 초대 코드를 함께 돌려준다.
    응답에는 방 인원수나 참여자 목록이 절대 들어가지 않는다.
    """
    init_db()
    data = request.get_json(silent=True) or {}
    nickname = _clean_nickname(data.get("nickname"))
    color = _clean_color(data.get("color"))
    raw_code = (data.get("invite_code") or "").strip().upper().replace(" ", "")
    if not nickname:
        return jsonify(ok=False, error="닉네임을 입력해 주세요."), 400

    now = int(time.time())
    uid = uuid.uuid4().hex
    token = secrets.token_urlsafe(32)
    with get_db() as conn:
        room_id = None
        invite_code = None
        if raw_code:
            if not INVITE_RE.match(raw_code):
                return (
                    jsonify(ok=False, error="초대 코드는 RO-1234 형식이에요."),
                    400,
                )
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
            invite_code = new_invite_code(conn, room_id, uid)

    resp = jsonify(
        ok=True,
        token=token,
        nickname=nickname,
        color=color,
        invite_code=invite_code,
        new_room=bool(invite_code),
    )
    resp.set_cookie(
        "rotalk_token", token, max_age=400 * 86400, httponly=True, samesite="Lax"
    )
    return resp


@app.get("/api/me")
def me():
    init_db()
    with get_db() as conn:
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
    """이미 입장한 사용자의 닉네임·말풍선 색 변경."""
    init_db()
    data = request.get_json(silent=True) or {}
    nickname = _clean_nickname(data.get("nickname"))
    color = _clean_color(data.get("color"))
    if not nickname:
        return jsonify(ok=False, error="닉네임을 입력해 주세요."), 400
    with get_db() as conn:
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
    if token:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),)
            )
    resp = jsonify(ok=True)
    resp.delete_cookie("rotalk_token")
    return resp


@app.post("/api/invite")
def create_invite():
    """방에 입장한 누구나 새 초대 코드를 발급할 수 있다."""
    init_db()
    with get_db() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        code = new_invite_code(conn, sess["room_id"], sess["user_id"])
    if not code:
        return jsonify(ok=False, error="초대 코드를 만들지 못했어요. 잠시 후 다시요."), 500
    return jsonify(ok=True, code=code)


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
    with get_db() as conn:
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
        with get_db() as conn:
            sess = current_session(conn)
            if not sess:
                return _unauthorized()
            media = conn.execute(
                "SELECT * FROM media WHERE id = ?", (mid,)
            ).fetchone()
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
    with get_db() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        cur = conn.execute(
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
        msg_id = cur.lastrowid
        row = conn.execute(
            "SELECT " + MSG_COLS + " FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
        uid = sess["user_id"]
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

    with get_db() as conn:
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
    try:
        os.makedirs(media_dir(mid), exist_ok=True)
    except OSError:
        return jsonify(ok=False, error="저장 공간을 준비하지 못했어요."), 500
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

    with get_db() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        row = conn.execute(
            "SELECT user_id, room_id, total_chunks FROM media WHERE id = ?", (mid,)
        ).fetchone()
    if not row or row["user_id"] != sess["user_id"] or row["room_id"] != sess["room_id"]:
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

    try:
        d = media_dir(mid)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "%04d.bin" % idx), "wb") as f:
            f.write(raw)
    except OSError:
        return jsonify(ok=False, error="조각을 저장하지 못했어요."), 500
    return jsonify(ok=True, index=idx, size=len(raw))


@app.post("/api/media/complete")
def media_complete():
    init_db()
    data = request.get_json(silent=True) or {}
    mid = (data.get("media_id") or "").strip()
    if not _valid_media_id(mid):
        return jsonify(ok=False, error="업로드 정보가 올바르지 않아요."), 400

    with get_db() as conn:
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
        d = media_dir(mid)
        total = 0
        for i in range(row["total_chunks"]):
            p = os.path.join(d, "%04d.bin" % i)
            if not os.path.isfile(p):
                return (
                    jsonify(
                        ok=False,
                        error="아직 다 올라오지 않았어요. (%d/%d 조각)"
                        % (i, row["total_chunks"]),
                        received=i,
                        total_chunks=row["total_chunks"],
                    ),
                    400,
                )
            total += os.path.getsize(p)
        if total != row["total_size"]:
            _remove_media_dir(mid)
            conn.execute("DELETE FROM media WHERE id = ?", (mid,))
            return jsonify(ok=False, error="파일이 손상됐어요. 다시 올려 주세요."), 400
        conn.execute("UPDATE media SET ready = 1 WHERE id = ?", (mid,))

    return jsonify(
        ok=True, media_id=mid, total_size=total, total_chunks=row["total_chunks"]
    )


@app.get("/api/media/<media_id>/chunk/<int:idx>")
def media_chunk_get(media_id, idx):
    # 조각 하나(최대 96KB)씩 내려주고, 브라우저가 Blob으로 이어 붙인다.
    if not _valid_media_id(media_id):
        abort(404)
    init_db()
    with get_db() as conn:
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
    path = os.path.join(media_dir(media_id), "%04d.bin" % idx)
    if not os.path.isfile(path):
        abort(404)
    resp = send_file(
        path,
        mimetype="application/octet-stream",
        conditional=False,
        max_age=31536000,
    )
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
    with get_db() as conn:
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
    with get_db() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "INSERT OR IGNORE INTO user_stickers (user_id, pack_key, added_at)"
            " VALUES (?, ?, ?)",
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
    with get_db() as conn:
        sess = current_session(conn)
        if not sess:
            return _unauthorized()
        conn.execute(
            "DELETE FROM user_stickers WHERE user_id = ? AND pack_key = ?",
            (sess["user_id"], key),
        )
        return jsonify(ok=True, packs=my_pack_keys(conn, sess["user_id"]))


# ── 오류 응답 ────────────────────────────────────────────────


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="없는 주소예요."), 404
    return ("찾을 수 없어요 (404)", 404, {"Content-Type": "text/plain; charset=utf-8"})


@app.errorhandler(413)
def too_large(_e):
    return jsonify(ok=False, error="요청이 너무 커요. 파일을 조각으로 나눠 보내 주세요."), 413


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


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    print("ROtalk PWA running on http://%s:%d  (data: %s)" % (host, port, DATA_DIR))
    app.run(host=host, port=port, threaded=True, debug=False)
