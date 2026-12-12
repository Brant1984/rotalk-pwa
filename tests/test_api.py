"""ROtalk PWA 자체 점검 — 서버를 임시로 띄워 API 왕복을 검증하고 반드시 종료한다.

실행: python3 tests/test_api.py
"""

import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = None
FAILS = []
CHECKS = 0


# ── HTTP 헬퍼 ────────────────────────────────────────────────


def call(method, path, body=None, token=None, raw=False, base=None):
    url = (base or BASE) + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            payload = r.read()
            return r.status, (payload if raw else json.loads(payload.decode("utf-8"))), dict(r.headers)
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except Exception:
            parsed = payload
        return e.code, parsed, dict(e.headers)


def check(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print("  ✅ %s" % name)
    else:
        print("  ❌ %s %s" % (name, detail))
        FAILS.append(name)


def forbidden_keys(obj, path="$"):
    """인원수·참여자·읽음 관련 키가 응답 어디에도 없는지 재귀 검사."""
    bad = []
    banned = (
        "member", "participant", "user_count", "usercount", "users", "online",
        "read_count", "read_by", "readby", "unread", "readers", "room_size",
        "people", "headcount", "count"
    )
    if isinstance(obj, dict):
        for k, v in obj.items():
            if any(b == k.lower() or k.lower().endswith("_" + b) for b in banned):
                bad.append(path + "." + k)
            bad += forbidden_keys(v, path + "." + k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            bad += forbidden_keys(v, "%s[%d]" % (path, i))
    return bad


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_ready(base, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/api/healthz", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def main():
    global BASE
    port = free_port()
    data_dir = tempfile.mkdtemp(prefix="rotalk-test-")
    env = dict(os.environ, PORT=str(port), DATA_DIR=data_dir, HOST="127.0.0.1")
    BASE = "http://127.0.0.1:%d" % port
    proc = subprocess.Popen(
        [sys.executable, "server.py"],
        cwd=BASE_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        if not wait_ready(BASE):
            out = proc.stdout.read().decode("utf-8", "ignore") if proc.stdout else ""
            print("서버가 뜨지 않았어요:\n" + out[-2000:])
            return 1

        # ── 1. 앱 셸 / PWA 정적 파일 ─────────────────────────
        print("\n[1] 앱 셸 · PWA 파일")
        for path in ("/", "/manifest.webmanifest", "/sw.js",
                     "/icons/icon-192.png", "/icons/icon-512.png",
                     "/icons/icon-maskable-512.png", "/offline.html"):
            status, _, headers = call("GET", path, raw=True)
            check("GET %s = 200" % path, status == 200, "(%s)" % status)

        status, manifest, headers = call("GET", "/manifest.webmanifest")
        check("manifest content-type", "manifest+json" in headers.get("Content-Type", ""),
              headers.get("Content-Type", ""))
        check("manifest name", manifest.get("name") == "ROtalk · 로톡", manifest.get("name"))
        check("manifest short_name", manifest.get("short_name") == "로톡", manifest.get("short_name"))
        check("manifest display=standalone", manifest.get("display") == "standalone")
        check("manifest orientation=portrait", manifest.get("orientation") == "portrait")
        check("manifest start_url=/", manifest.get("start_url") == "/")
        sizes = {i.get("sizes") for i in manifest.get("icons", [])}
        check("manifest icons 192/512", {"192x192", "512x512"}.issubset(sizes), str(sizes))

        status, sw, headers = call("GET", "/sw.js", raw=True)
        sw_text = sw.decode("utf-8")
        check("sw has fetch handler", "addEventListener(\"fetch\"" in sw_text)
        check("sw has install handler", "addEventListener(\"install\"" in sw_text)
        check("sw api network-first (no cache)", "isApi(url)" in sw_text)

        # ── 2. 두 사람 입장 ─────────────────────────────────
        print("\n[2] 독립 세션 · 초대 코드")
        st, d, _ = call("POST", "/api/session", {"nickname": "로이아빠", "color": "#FF7A3D"})
        check("A 새 방 입장", st == 200 and d.get("ok"), str(d)[:200])
        token_a = d.get("token")
        code_a = d.get("invite_code") or ""
        check("A 방장 토큰 발급", bool(token_a))
        check("A 초대 코드 RO-XXXX", bool(__import__("re").match(r"^RO-[0-9]{4}$", code_a)), code_a)

        st, d2, _ = call("POST", "/api/session", {"nickname": "로이엄마", "color": "#2E9E72", "invite_code": code_a})
        check("B 초대 코드로 입장", st == 200 and d2.get("ok"), str(d2)[:200])
        token_b = d2.get("token")

        # 세션 토큰은 DB에 해시로만 저장된다
        import sqlite3
        db = sqlite3.connect(os.path.join(data_dir, "rotalk.db"))
        dump = "\n".join(db.iterdump())
        db.close()
        check("DB에 평문 토큰 없음", token_a not in dump and token_b not in dump)
        check("B 다른 세션 토큰", token_b and token_b != token_a)
        check("B 응답에 새 방 코드 없음", not d2.get("invite_code"))

        st, d3, _ = call("POST", "/api/session", {"nickname": "낯선사람", "invite_code": "RO-0000"})
        check("없는 초대 코드는 404", st == 404 and not d3.get("ok"), "%s %s" % (st, d3))
        st, d4, _ = call("POST", "/api/session", {"nickname": " ", "invite_code": code_a})
        check("빈 닉네임은 400", st == 400)
        st, d5, _ = call("POST", "/api/session", {"nickname": "형식오류", "invite_code": "ABC"})
        check("형식 오류 초대 코드 400", st == 400)

        # ── 3. 인증 없이는 막힌다 ────────────────────────────
        print("\n[3] 인증 경계")
        for method, path, body in (
            ("GET", "/api/messages", None),
            ("GET", "/api/me", None),
            ("POST", "/api/invite", None),
            ("POST", "/api/messages", {"text": "hi"}),
            ("GET", "/api/stickers/mine", None),
        ):
            st, _, _ = call(method, path, body)
            check("%s %s → 401" % (method, path), st == 401, "(%s)" % st)
        st, d, _ = call("GET", "/api/messages", token="bogus-token-123")
        check("가짜 토큰 401", st == 401)

        # ── 4. 메시지 왕복 + after_id 증분 ───────────────────
        print("\n[4] 메시지 · after_id 증분 조회")
        st, m1, _ = call("POST", "/api/messages", {"text": "오늘 저녁 뭐 먹을까?"}, token=token_b)
        check("B 텍스트 전송", st == 200 and m1.get("ok"), str(m1)[:160])
        mid1 = m1["message"]["id"]
        st, m2, _ = call("POST", "/api/messages", {"text": "로이랑 같이 먹을래 😊"}, token=token_a)
        check("A 답장 전송", st == 200 and m2.get("ok"))
        mid2 = m2["message"]["id"]

        st, inbox_a, _ = call("GET", "/api/messages", token=token_a)
        texts = [m.get("text") for m in inbox_a.get("messages", [])]
        check("A가 B 메시지 수신", "오늘 저녁 뭐 먹을까?" in texts, str(texts))
        check("A 자신 메시지 is_mine", [m for m in inbox_a["messages"] if m["id"] == mid2][0]["is_mine"] is True)
        check("A 남 메시지 is_mine=False", [m for m in inbox_a["messages"] if m["id"] == mid1][0]["is_mine"] is False)

        st, inc_b, _ = call("GET", "/api/messages?after_id=%d" % mid1, token=token_b)
        ids = [m["id"] for m in inc_b.get("messages", [])]
        check("after_id 이후 것만 온다", ids == [mid2], str(ids))
        st, inc_b2, _ = call("GET", "/api/messages?after_id=%d" % mid2, token=token_b)
        check("새 메시지 없으면 빈 목록", inc_b2.get("messages") == [], str(inc_b2))

        st, d, _ = call("POST", "/api/messages", {"text": ""}, token=token_a)
        check("빈 텍스트 400", st == 400)

        # ── 5. 응답에 인원/참여자/읽음 없음 ──────────────────
        print("\n[5] 인원·참여자·읽음 비노출")
        payloads = {
            "/api/load": call("GET", "/api/load")[1],
            "/api/me": call("GET", "/api/me", token=token_a)[1],
            "/api/messages": call("GET", "/api/messages", token=token_a)[1],
            "/api/stickers/packs": call("GET", "/api/stickers/packs")[1],
            "/api/stickers/mine": call("GET", "/api/stickers/mine", token=token_a)[1],
            "/api/session": d2,
            "/api/invite": call("POST", "/api/invite", token=token_a)[1],
        }
        for name, payload in payloads.items():
            bad = forbidden_keys(payload)
            check("%s 키 검사" % name, not bad, str(bad))
        raw_msg = json.dumps(call("GET", "/api/messages", token=token_a)[1], ensure_ascii=False)
        check("메시지 응답에 닉네임만 있고 목록 API 없음",
              "members" not in raw_msg and "participants" not in raw_msg)

        # ── 6. 이모티콘 ─────────────────────────────────────
        print("\n[6] 이모티콘 스토어 · 전송")
        st, cat, _ = call("GET", "/api/stickers/packs")
        check("카탈로그 4팩 24종", len(cat.get("packs", [])) == 4 and len(cat.get("expr", [])) == 6,
              "%d packs" % len(cat.get("packs", [])))
        st, g, _ = call("POST", "/api/stickers/grab", {"key": "gom"}, token=token_b)
        check("B 콩이 강쥐 받기", st == 200 and "gom" in g.get("packs", []), str(g))
        st, mine, _ = call("GET", "/api/stickers/mine", token=token_b)
        check("B 내 이모티콘 1세트", mine.get("packs") == ["gom"], str(mine))
        st, sm, _ = call("POST", "/api/messages", {"msg_type": "sticker", "sticker_id": "gom:love"}, token=token_b)
        check("B 이모티콘 전송", st == 200 and sm.get("ok"))
        st, bad_st, _ = call("POST", "/api/messages", {"msg_type": "sticker", "sticker_id": "hack:1"}, token=token_b)
        check("없는 이모티콘 400", st == 400)
        st, _, hdrs = call("GET", "/api/stickers/img/gom/love", raw=True)
        check("이모티콘 그림 200", st == 200 and hdrs.get("Content-Type") == "image/webp")
        st, dr, _ = call("POST", "/api/stickers/drop", {"key": "gom"}, token=token_b)
        check("B 이모티콘 삭제", st == 200 and dr.get("packs") == [])

        # ── 7. 파일 청크 업로드/다운로드 ──────────────────────
        print("\n[7] 사진·동영상·파일 (96KB 조각)")
        blob = bytes(random.getrandbits(8) for _ in range(250 * 1024))
        chunk = 96 * 1024
        chunks = [blob[i:i + chunk] for i in range(0, len(blob), chunk)]
        import base64 as b64

        st, init, _ = call("POST", "/api/media/init", {
            "media_type": "file", "file_name": "가족사진모음.zip",
            "mime_type": "application/zip", "total_size": len(blob), "total_chunks": len(chunks),
        }, token=token_a)
        check("업로드 init", st == 200 and init.get("ok") and init.get("chunk_size") == chunk, str(init)[:160])
        media_id = init.get("media_id")
        ok_all = True
        for i, part in enumerate(chunks):
            st, up, _ = call("POST", "/api/media/chunk", {
                "media_id": media_id, "index": i, "data": b64.b64encode(part).decode("ascii"),
            }, token=token_a)
            ok_all = ok_all and st == 200 and up.get("size") == len(part)
        check("%d개 조각 업로드" % len(chunks), ok_all)
        st, done, _ = call("POST", "/api/media/complete", {"media_id": media_id}, token=token_a)
        check("업로드 완료", st == 200 and done.get("total_size") == len(blob), str(done)[:160])
        st, msg, _ = call("POST", "/api/messages", {
            "msg_type": "file", "media_id": media_id, "text": "가족사진 모음이야",
            "thumb": "data:image/png;base64,iVBORw0KGgo=",
        }, token=token_a)
        check("파일 메시지 전송", st == 200 and msg["message"].get("media_id") == media_id)
        check("파일 메타 노출", msg["message"].get("media_name") == "가족사진모음.zip"
              and msg["message"].get("media_size") == len(blob))

        got = b""
        ok_get = True
        for i in range(len(chunks)):
            st, part, hdrs = call("GET", "/api/media/%s/chunk/%d" % (media_id, i), token=token_b, raw=True)
            ok_get = ok_get and st == 200
            got += part
        check("B가 조각 다운로드 (%d개)" % len(chunks), ok_get)
        check("다운로드 내용이 원본과 동일", got == blob, "%d/%d bytes" % (len(got), len(blob)))

        st, _, _ = call("GET", "/api/media/%s/chunk/0" % media_id)
        check("토큰 없이 조각 접근 401", st == 401)
        st, _, _ = call("GET", "/api/media/%s/chunk/999" % media_id, token=token_b)
        check("범위 밖 조각 404", st == 404)

        # ── 8. 방 분리 ──────────────────────────────────────
        print("\n[8] 방 분리 (다른 방에서는 못 본다)")
        st, dc, _ = call("POST", "/api/session", {"nickname": "다른방", "color": "#3B82F6"})
        token_c = dc.get("token")
        code_c = dc.get("invite_code")
        check("C 새 방 생성", st == 200 and code_c != code_a)
        st, mc, _ = call("GET", "/api/messages", token=token_c)
        check("C 방은 메시지 0건", mc.get("messages") == [], str(mc)[:120])
        st, _, _ = call("GET", "/api/media/%s/chunk/0" % media_id, token=token_c, raw=True)
        check("C는 A방 파일 조각 404", st == 404)
        st, cross, _ = call("POST", "/api/messages", {"msg_type": "file", "media_id": media_id}, token=token_c)
        check("C가 A방 파일로 전송 400", st == 400)

        # ── 9. 입장한 사람 누구나 새 초대 코드 ───────────────
        print("\n[9] 초대 코드 재발급 · 새 참여자")
        st, inv, _ = call("POST", "/api/invite", token=token_b)
        code_new = inv.get("code", "")
        check("B가 새 초대 코드 발급", st == 200 and __import__("re").match(r"^RO-[0-9]{4}$", code_new), str(inv))
        st, dd, _ = call("POST", "/api/session", {"nickname": "할머니", "invite_code": code_new})
        check("새 코드로 D 입장", st == 200 and dd.get("ok"))
        st, md, _ = call("GET", "/api/messages", token=dd.get("token"))
        check("D가 기존 대화를 본다", len(md.get("messages", [])) >= 3, "%d건" % len(md.get("messages", [])))
        check("D 응답에도 인원 정보 없음", not forbidden_keys({"/api/session": dd}))

        # ── 10. 프로필 변경 ─────────────────────────────────
        print("\n[10] 프로필 변경")
        st, pj, _ = call("POST", "/api/join", {"nickname": "로이아빠2", "color": "#A855F7"}, token=token_a)
        check("닉네임·색 변경", st == 200 and pj.get("nickname") == "로이아빠2")
        st, me, _ = call("GET", "/api/me", token=token_a)
        check("바뀐 프로필 반영", me.get("nickname") == "로이아빠2" and me.get("color") == "#A855F7")
        st, _, _ = call("POST", "/api/logout", token=token_a)
        st2, _, _ = call("GET", "/api/me", token=token_a)
        check("로그아웃 후 토큰 무효", st == 200 and st2 == 401)

        # ── 결과 ────────────────────────────────────────────
        print("\n" + "=" * 46)
        if FAILS:
            print("실패 %d / 검사 %d" % (len(FAILS), CHECKS))
            for f in FAILS:
                print(" -", f)
            return 1
        print("모든 검사 통과 (%d개)" % CHECKS)
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        print("서버 종료됨 (pid %s)" % proc.pid)
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
