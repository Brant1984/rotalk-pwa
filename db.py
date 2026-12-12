"""로톡 DB 계층 — `DATABASE_URL` 이 있으면 PostgreSQL, 없으면 로컬 SQLite.

앱 코드는 어느 쪽인지 몰라도 되게 쓴다.

- 자리표시자는 `?` 하나만 쓴다. PostgreSQL 로 보낼 때 `%s` 로 바꾼다.
- 행은 `row["컬럼"]` 로 읽는다 (SQLite·PostgreSQL 둘 다 같은 모양).
- 자동 증가 id 는 `insert_id()` 로 받는다
  (SQLite 는 lastrowid, PostgreSQL 은 `RETURNING id`).
- 사진·동영상·파일 조각은 `media_chunks` 테이블의 BLOB/BYTEA 로 보관한다
  (Render 무료 서버가 재시작돼도 첨부파일이 남는다).
- PostgreSQL 연결은 작은 풀로 재사용한다. 1.5초 폴링에서 매번 새로
  접속(TLS 핸드셰이크)하면 느려지기 때문이다.

환경변수
    DATABASE_URL   예) postgresql://user:pass@ep-xxx.neon.tech/neondb?sslmode=require
                   없으면 data/rotalk.db (SQLite)
    DATA_DIR       SQLite 파일 위치 (기본 ./data)
"""

from __future__ import annotations

import contextlib
import os
import queue
import re
import sqlite3
import ssl
import threading
import time
import urllib.parse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

POOL_MAX = 6            # 동시에 열어 두는 PostgreSQL 연결 수
IDLE_PING_SECONDS = 60  # 이만큼 놀고 있던 연결은 쓰기 전에 SELECT 1 로 확인
CONNECT_TIMEOUT = "10"
APP_NAME = "rotalk-pwa"


class DBError(RuntimeError):
    """DB 를 쓰지 못했을 때 (설정 오류·연결 실패). 사용자에게는 503 으로 나간다."""


# ── 상태 ─────────────────────────────────────────────────────
_backend = "sqlite"     # "sqlite" | "postgres"
_url = ""
_driver = None          # "psycopg" | "pg8000"
_lock = threading.RLock()
_inited = False
_last_fail = 0.0
_sem = None
_pool = None

# 테스트에서 실행한 SQL 을 모아 방언 검증에 쓴다 (ROTALK_SQL_LOG=1)
SQL_LOG = [] if os.environ.get("ROTALK_SQL_LOG") else None


def data_dir():
    return os.environ.get("DATA_DIR") or os.path.join(BASE_DIR, "data")


def sqlite_path():
    return os.path.join(data_dir(), "rotalk.db")


# ── 설정 ─────────────────────────────────────────────────────


def _detect_driver():
    if os.environ.get("ROTALK_PG_DRIVER") == "pg8000":
        try:
            import pg8000.dbapi  # noqa: F401

            return "pg8000"
        except ImportError:
            pass
    try:
        import psycopg  # noqa: F401

        return "psycopg"
    except ImportError:
        pass
    try:
        import pg8000.dbapi  # noqa: F401

        return "pg8000"
    except ImportError:
        return None


def configure(url=None):
    """DATABASE_URL 을 읽어 백엔드를 정한다. import 직후 한 번만 부른다."""
    global _backend, _url, _driver, _sem, _pool
    raw = (url if url is not None else os.environ.get("DATABASE_URL") or "").strip()
    if raw.lower().startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    with _lock:
        _url = raw
        if not raw:
            _backend, _driver, _sem, _pool = "sqlite", None, None, None
        else:
            _backend = "postgres"
            _driver = _detect_driver()
            _sem = threading.BoundedSemaphore(POOL_MAX)
            _pool = queue.LifoQueue()
    return _backend


def backend():
    return _backend

def reset_state():
    """테스트 전용 — 스키마 초기화 표시와 실패 시각을 지운다."""
    global _inited, _last_fail
    with _lock:
        _inited = False
        _last_fail = 0.0


def driver():
    return _driver


def is_postgres():
    return _backend == "postgres"


def storage_kind():
    """API 에 노출하는 저장소 종류 (주소·계정은 절대 담지 않는다)."""
    return "postgres" if is_postgres() else "sqlite"


def storage_label():
    return "외부 DB (PostgreSQL)" if is_postgres() else "이 기기 (SQLite)"


def _is_local_host(host):
    host = (host or "").lower()
    return (
        host in ("", "localhost", "127.0.0.1", "::1", "0.0.0.0")
        or host.startswith("/")
        or host.startswith("::1")
    )


def _safe_error(exc):
    """오류 메시지에서 접속 문자열·비밀번호를 지운다."""
    msg = "%s: %s" % (type(exc).__name__, exc)
    for secret in ("password", "passwd"):
        msg = re.sub(secret + r"=[^ &\"]+", secret + "=***", msg, flags=re.I)
    msg = re.sub(r"://[^@\s]+@", "://***@", msg)
    return msg[:300]


# libpq 가 아는 접속 키만 넘긴다 (Supabase·Prisma 식 URL 의 pgbouncer=, connection_limit=
# 같은 값은 libpq 가 오류로 되돌린다).
LIBPQ_KEYS = {
    "host", "hostaddr", "port", "dbname", "user", "password", "passfile",
    "channel_binding", "connect_timeout", "client_encoding", "options",
    "application_name", "fallback_application_name", "keepalives",
    "keepalives_idle", "keepalives_interval", "keepalives_count",
    "tcp_user_timeout", "sslmode", "sslcompression", "sslcert", "sslkey",
    "sslrootcert", "sslcrl", "sslcrldir", "requirepeer",
    "ssl_min_protocol_version", "ssl_max_protocol_version", "gssencmode",
    "target_session_attrs", "service", "load_balance_hosts",
}


def _only_libpq(cfg):
    return {k: v for k, v in cfg.items() if k in LIBPQ_KEYS}


def _sanitize_url(url):
    """URL 쿼리에서 libpq 가 모르는 파라미터를 뺀다.

    libpq 의 URI 파서는 `?pgbouncer=true` 같은 값을 만나면 **파싱 자체를 거부**한다.
    Supabase·Prisma 식 URL 을 그대로 붙여 넣어도 동작하도록 먼저 걸러 낸다.
    """
    if "?" not in url:
        return url
    base, _, query = url.partition("?")
    keep = []
    for part in query.split("&"):
        if not part:
            continue
        name = part.split("=", 1)[0].strip().lower()
        if name in LIBPQ_KEYS:
            keep.append(part)
    return base + (("?" + "&".join(keep)) if keep else "")


def pg_config():
    """드라이버에 넘길 접속 설정. (비밀번호 포함 — 로그에 남기지 않는다)"""
    if _driver is None:
        raise DBError(
            "PostgreSQL 드라이버가 없어요. requirements.txt 의 psycopg[binary] 를 설치해 주세요."
        )
    if not _url:
        raise DBError("DATABASE_URL 이 비어 있어요.")
    if _driver == "psycopg":
        from psycopg.conninfo import conninfo_to_dict

        try:
            cfg = conninfo_to_dict(_sanitize_url(_url))
        except Exception as exc:  # libpq 파서가 거부
            raise DBError("DATABASE_URL 형식이 올바르지 않아요 (%s)" % _safe_error(exc))
        host = cfg.get("host", "") or ""
        if not cfg.get("sslmode") and not _is_local_host(host):
            # Neon·Supabase 는 SSL 이 필수다. 원격 호스트면 기본값을 require 로.
            cfg["sslmode"] = "require"
        cfg.setdefault("connect_timeout", CONNECT_TIMEOUT)
        cfg.setdefault("application_name", APP_NAME)
        return _only_libpq(cfg)
    return _pg_config_pg8000()


def psycopg_kwargs():
    """psycopg.connect 에 그대로 넘길 값 (libpq 설정 + 드라이버 옵션)."""
    from psycopg.rows import dict_row

    kwargs = dict(pg_config())
    kwargs["row_factory"] = dict_row
    # PgBouncer·Neon 풀러·Supabase 트랜잭션 풀러에서는 이름 있는
    # prepared statement 가 깨진다. 자동 prepare 를 꺼 두면 어디서나 안전하다.
    kwargs["prepare_threshold"] = None
    return kwargs


def _pg_config_pg8000():
    u = urllib.parse.urlsplit(_url)
    if u.scheme not in ("postgresql", "postgres"):
        raise DBError("DATABASE_URL 은 postgresql:// 로 시작해야 해요.")
    q = urllib.parse.parse_qs(u.query or "")
    host = u.hostname or ""
    sslmode = (q.get("sslmode") or [""])[0].lower()
    if not sslmode:
        sslmode = "disable" if _is_local_host(host) else "require"
    cfg = {
        "user": urllib.parse.unquote(u.username or "postgres"),
        "password": urllib.parse.unquote(u.password) if u.password else None,
        "host": host or "localhost",
        "port": u.port or 5432,
        "database": (u.path or "/").lstrip("/") or "postgres",
        "timeout": int(CONNECT_TIMEOUT),
        "application_name": APP_NAME,
    }
    if sslmode in ("require", "prefer", "allow", "verify-ca", "verify-full"):
        ctx = ssl.create_default_context()
        if sslmode != "verify-full":
            # libpq 의 require/prefer 는 인증서 검증을 하지 않는다
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        cfg["ssl_context"] = ctx
    return cfg


# ── 행 · 결과 ────────────────────────────────────────────────


class Row(dict):
    """`row["col"]` 과 `row[0]` 둘 다 되는 dict 행 (sqlite3.Row 흉내)."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return dict.__getitem__(self, key)


class Result:
    __slots__ = ("_rows", "lastrowid", "rowcount")

    def __init__(self, rows, lastrowid=None, rowcount=-1):
        self._rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


def _to_pg(sql):
    """`?` 자리표시자를 psycopg/pg8000 이 쓰는 `%s` 로 바꾼다."""
    return sql.replace("?", "%s") if "?" in sql else sql


class Conn:
    """SQLite·PostgreSQL 을 같은 방식으로 쓰게 해 주는 얇은 껍데기."""

    def __init__(self, raw, kind, drv=None):
        self.raw = raw
        self.kind = kind
        self.driver = drv

    def execute(self, sql, params=()):
        if SQL_LOG is not None:
            SQL_LOG.append(sql)
        params = tuple(params) if params else ()
        if self.kind == "sqlite":
            cur = self.raw.execute(sql, params)
            last = cur.lastrowid
            rc = cur.rowcount
            if cur.description is None:
                return Result([], lastrowid=last, rowcount=rc)
            return Result(
                [Row({k: r[k] for k in r.keys()}) for r in cur.fetchall()],
                lastrowid=last,
                rowcount=rc,
            )

        q = _to_pg(sql)
        args = params or None
        try:
            if self.driver == "psycopg":
                cur = self.raw.execute(q, args)
                rc = cur.rowcount
                if cur.description is None:
                    return Result([], rowcount=rc)
                return Result([Row(r) for r in cur.fetchall()], rowcount=rc)
            cur = self.raw.cursor()
            cur.execute(q, args)
            rc = cur.rowcount
            if cur.description is None:
                return Result([], rowcount=rc)
            names = [d[0] for d in cur.description]
            return Result([Row(dict(zip(names, r))) for r in cur.fetchall()], rowcount=rc)
        except DBError:
            raise
        except Exception as exc:
            raise DBError("DB 오류: " + _safe_error(exc)) from exc


# ── SQLite ───────────────────────────────────────────────────


def _open_sqlite():
    path = sqlite_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    raw = sqlite3.connect(path, timeout=15)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA journal_mode=WAL;")
    raw.execute("PRAGMA foreign_keys=ON;")
    raw.execute("PRAGMA busy_timeout=15000;")
    return Conn(raw, "sqlite")


# ── PostgreSQL ───────────────────────────────────────────────


def _new_pg():
    try:
        if _driver == "psycopg":
            import psycopg

            return psycopg.connect(**psycopg_kwargs())
        import pg8000.dbapi

        return pg8000.dbapi.connect(**pg_config())
    except DBError:
        raise
    except Exception as exc:
        raise DBError("PostgreSQL 에 연결하지 못했어요: " + _safe_error(exc)) from exc


def _is_dead(raw):
    try:
        if _driver == "psycopg":
            return bool(getattr(raw, "closed", False)) or bool(getattr(raw, "broken", False))
        return bool(getattr(raw, "is_closed", False))
    except Exception:
        return True


def _close_quiet(raw):
    try:
        raw.rollback()
    except Exception:
        pass
    try:
        raw.close()
    except Exception:
        pass


def _ping(raw):
    if _driver == "psycopg":
        raw.execute("SELECT 1")
    else:
        cur = raw.cursor()
        cur.execute("SELECT 1")
    try:
        raw.rollback()
    except Exception:
        pass


def _acquire_pg():
    if _sem is None:
        raise DBError("DB 설정이 준비되지 않았어요.")
    if not _sem.acquire(timeout=20):
        raise DBError("DB 연결이 몰려 있어요. 잠시 후 다시 시도해 주세요.")
    try:
        while True:
            try:
                raw, last_used = _pool.get_nowait()
            except queue.Empty:
                return _new_pg()
            if _is_dead(raw):
                _close_quiet(raw)
                continue
            if time.time() - last_used > IDLE_PING_SECONDS:
                try:
                    _ping(raw)
                except Exception:
                    _close_quiet(raw)
                    continue
            return raw
    except BaseException:
        _sem.release()
        raise


def _release_pg(raw, ok):
    keep = False
    try:
        if ok and not _is_dead(raw):
            try:
                _pool.put_nowait((raw, time.time()))
                keep = True
            except queue.Full:
                keep = False
    finally:
        if not keep:
            _close_quiet(raw)
        _sem.release()


# ── 연결 컨텍스트 ────────────────────────────────────────────


@contextlib.contextmanager
def connect():
    """`with db.connect() as conn:` — 정상 종료면 commit, 예외면 rollback."""
    if not is_postgres():
        conn = _open_sqlite()
        try:
            yield conn
            conn.raw.commit()
        except BaseException:
            try:
                conn.raw.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.raw.close()
        return

    raw = _acquire_pg()
    conn = Conn(raw, "postgres", _driver)
    ok = True
    try:
        yield conn
        raw.commit()
    except BaseException:
        ok = False
        try:
            raw.rollback()
        except Exception:
            pass
        raise
    finally:
        _release_pg(raw, ok)


# ── 스키마 ───────────────────────────────────────────────────


def schema_statements():
    """방언에 맞는 DDL 목록. (테스트에서 PostgreSQL 문법 검증에 그대로 쓴다)"""
    pg = is_postgres()
    id_pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    blob = "BYTEA" if pg else "BLOB"
    return [
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY,
            created_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL,
            nickname TEXT NOT NULL,
            color TEXT NOT NULL,
            joined_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS invites (
            code TEXT PRIMARY KEY,
            room_id TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at BIGINT NOT NULL,
            token TEXT NOT NULL DEFAULT '',
            one_time SMALLINT NOT NULL DEFAULT 0,
            used_at BIGINT,
            used_by TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS messages (
            id %s,
            room_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            nickname TEXT NOT NULL,
            color TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at BIGINT NOT NULL,
            msg_type TEXT NOT NULL DEFAULT 'text',
            sticker_id TEXT NOT NULL DEFAULT '',
            media_id TEXT NOT NULL DEFAULT '',
            media_name TEXT NOT NULL DEFAULT '',
            media_mime TEXT NOT NULL DEFAULT '',
            media_size BIGINT NOT NULL DEFAULT 0,
            media_chunks BIGINT NOT NULL DEFAULT 0,
            thumb TEXT NOT NULL DEFAULT ''
        )
        """ % id_pk,
        """
        CREATE TABLE IF NOT EXISTS media (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            media_type TEXT NOT NULL,
            file_name TEXT NOT NULL DEFAULT '',
            mime_type TEXT NOT NULL DEFAULT '',
            total_size BIGINT NOT NULL DEFAULT 0,
            total_chunks BIGINT NOT NULL DEFAULT 0,
            created_at BIGINT NOT NULL,
            ready SMALLINT NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS media_chunks (
            media_id TEXT NOT NULL,
            idx BIGINT NOT NULL,
            size BIGINT NOT NULL,
            data %s NOT NULL,
            PRIMARY KEY (media_id, idx)
        )
        """ % blob,
        """
        CREATE TABLE IF NOT EXISTS user_stickers (
            user_id TEXT NOT NULL,
            pack_key TEXT NOT NULL,
            added_at BIGINT NOT NULL,
            PRIMARY KEY (user_id, pack_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            room_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            muted SMALLINT NOT NULL DEFAULT 0,
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL,
            last_ok BIGINT NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_messages_room_id ON messages(room_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_invites_room ON invites(room_id)",
        # 1회용 초대 링크 토큰 (v2.1.0). 예전 DB 는 _ensure_columns 가 token 을 먼저 채운 뒤
        # 이 문장이 실행된다 (init_db 가 테이블 → 칼럼 보강 → 인덱스 순서로 돈다).
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_invites_token ON invites(token) WHERE token <> ''",
        "CREATE INDEX IF NOT EXISTS idx_media_room ON media(room_id, ready)",
        "CREATE INDEX IF NOT EXISTS idx_push_room ON push_subscriptions(room_id, muted)",
    ]


def table_columns(conn, table):
    if is_postgres():
        rows = conn.execute(
            "SELECT column_name AS name FROM information_schema.columns"
            " WHERE table_name = ? AND table_schema = current_schema()",
            (table,),
        ).fetchall()
        return {r["name"] for r in rows}
    return {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def _ensure_columns(conn, table, wanted):
    """v1 DB 를 그대로 열어도 빠진 칼럼을 채워 준다."""
    have = table_columns(conn, table)
    for name, decl in wanted.items():
        if name not in have:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))


def init_db(force=False):
    """스키마를 한 번만 만든다. 실패하면 다음 요청에서 다시 시도한다."""
    global _inited, _last_fail
    if _inited and not force:
        return False
    with _lock:
        if _inited and not force:
            return False
        if not force and time.time() - _last_fail < 3:
            raise DBError("데이터베이스를 준비하는 중이에요. 잠시 후 다시 시도해 주세요.")
        try:
            with connect() as conn:
                stmts = schema_statements()
                # 1) 테이블 먼저 → 2) 빠진 칼럼 보강 → 3) 인덱스.
                #    (예전 invites 테이블에 token 칼럼이 없어도 인덱스가 실패하지 않는다)
                for stmt in stmts:
                    if stmt.lstrip().upper().startswith("CREATE TABLE"):
                        conn.execute(stmt)
                _ensure_columns(conn, "messages", {
                    "msg_type": "TEXT NOT NULL DEFAULT 'text'",
                    "sticker_id": "TEXT NOT NULL DEFAULT ''",
                    "media_id": "TEXT NOT NULL DEFAULT ''",
                    "media_name": "TEXT NOT NULL DEFAULT ''",
                    "media_mime": "TEXT NOT NULL DEFAULT ''",
                    "media_size": "BIGINT NOT NULL DEFAULT 0",
                    "media_chunks": "BIGINT NOT NULL DEFAULT 0",
                    "thumb": "TEXT NOT NULL DEFAULT ''",
                })
                _ensure_columns(conn, "media", {
                    "ready": "SMALLINT NOT NULL DEFAULT 0",
                })
                _ensure_columns(conn, "invites", {
                    "token": "TEXT NOT NULL DEFAULT ''",
                    "one_time": "SMALLINT NOT NULL DEFAULT 0",
                    "used_at": "BIGINT",
                    "used_by": "TEXT NOT NULL DEFAULT ''",
                })
                for stmt in stmts:
                    if not stmt.lstrip().upper().startswith("CREATE TABLE"):
                        conn.execute(stmt)
        except Exception:
            _last_fail = time.time()
            raise
        _inited = True
        return True


# ── 공통 쿼리 도우미 ─────────────────────────────────────────


def insert_id(conn, sql, params=()):
    """INSERT 한 행의 자동 증가 id 를 돌려준다."""
    if getattr(conn, "kind", _backend) == "postgres":
        row = conn.execute(sql + " RETURNING id", params).fetchone()
        return int(row["id"]) if row else None
    return conn.execute(sql, params).lastrowid


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, value, int(time.time())),
    )


configure()
