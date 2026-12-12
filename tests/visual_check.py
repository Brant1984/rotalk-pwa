"""모바일(390×844) 뷰포트에서 실제 렌더링을 확인하고 미리보기 이미지를 만든다.

사전에 서버가 떠 있어야 한다:
    PORT=8099 DATA_DIR=/tmp/rotalk-visual python3 server.py &
    BASE_URL=http://127.0.0.1:8099 python3 tests/visual_check.py
"""

import os
import re
import sys
import time

from playwright.sync_api import sync_playwright
from PIL import Image, ImageDraw, ImageFont

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8099")
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "downloads")
OUT_DIR = os.path.abspath(OUT_DIR)
SHELL = "/workspace/.cache/ms-playwright/chromium_headless_shell-1259/chrome-headless-shell-linux64/chrome-headless-shell"

os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/tmp/pwlibs/usr/lib/x86_64-linux-gnu")

DEVICE = dict(
    viewport={"width": 390, "height": 844},
    device_scale_factor=2,
    is_mobile=True,
    has_touch=True,
    user_agent=(
        "Mozilla/5.0 (Linux; Android 14; SM-S918N) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    ),
    locale="ko-KR",
    color_scheme="light",
)


def join(ctx, nickname, code=""):
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.goto(BASE + "/", wait_until="networkidle")
    page.wait_for_selector("#profileModal.open", timeout=10000)
    if code:
        page.fill("#inviteCodeInput", code)
    page.fill("#nickInput", nickname)
    page.click("#saveProfileBtn")
    page.wait_for_selector("#profileModal.open", state="detached", timeout=10000)
    page.errors = errors
    return page


def main():
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=SHELL if os.path.isfile(SHELL) else None)
        ctx_a = browser.new_context(**DEVICE)
        page_a = join(ctx_a, "로이아빠")
        # 새 방 코드 확인
        code = page_a.text_content("#inviteCodeText").strip()
        assert re.match(r"^RO-[0-9]{4}$", code), "invite code not issued: %r" % code
        print("room code:", code)
        page_a.click("#closeInviteBtn")

        ctx_b = browser.new_context(**DEVICE)
        page_b = join(ctx_b, "로이엄마", code)

        # B: 텍스트 → 스티커 팩 받기 → 스티커 전송
        page_b.fill("#msgInput", "오늘 저녁 뭐 먹을까?")
        page_b.click("#sendBtn")
        page_b.wait_for_timeout(600)

        page_b.click("#storeBtn")
        page_b.wait_for_selector(".store.open", timeout=8000)
        page_b.wait_for_timeout(2900)  # 입장 토스트가 사라진 뒤에 촬영
        page_b.screenshot(path=os.path.join(OUT_DIR, "rotalk-pwa-preview-store.png"))
        # 스토어의 첫 팩 '받기' 버튼
        page_b.click(".store-body .act")
        page_b.wait_for_timeout(900)
        page_b.click("#storeClose")
        page_b.wait_for_timeout(300)

        page_b.click("#emojiBtn")
        page_b.wait_for_timeout(600)
        page_b.click(".tray-grid button")
        page_b.wait_for_timeout(700)

        # A: 답장
        page_a.fill("#msgInput", "로이랑 같이 먹을래 😊")
        page_a.click("#sendBtn")
        page_a.wait_for_timeout(1500)
        page_a.screenshot(path=os.path.join(OUT_DIR, "rotalk-pwa-preview-chat.png"))

        # PWA: 서비스 워커 등록 + 설치 안내 + 매니페스트 연결 확인
        info = page_a.evaluate(
            """async () => {
              const regs = await navigator.serviceWorker.getRegistrations();
              const link = document.querySelector('link[rel=manifest]');
              const mf = link ? await fetch(link.href).then(r => r.json()).catch(() => null) : null;
              return { sw: regs.length, manifest: mf && mf.name, display: mf && mf.display };
            }"""
        )
        print("pwa:", info)
        assert info["sw"] >= 1, "service worker not registered"
        assert info["manifest"] == "ROtalk · 로톡", info
        assert info["display"] == "standalone", info

        # 설치 프롬프트가 없는 브라우저: 크롬 ⋮ 메뉴 안내 토스트가 떠야 한다
        page_a.click("#profileBtn")
        page_a.wait_for_selector("#profileModal.open", timeout=5000)
        page_a.click("#installProfileBtn")
        page_a.wait_for_timeout(400)
        toast = page_a.text_content("#toastEl") or ""
        print("install guidance:", toast)
        assert "앱 설치" in toast, toast
        page_a.click("#cancelProfileBtn")

        # 오프라인: 서비스 워커가 앱 셸을 돌려주고 오프라인 안내 바가 보여야 한다
        page_off = ctx_a.new_page()
        page_off.goto(BASE + "/", wait_until="networkidle")
        page_off.wait_for_timeout(1200)
        ctx_a.set_offline(True)
        page_off.reload(wait_until="domcontentloaded")
        page_off.wait_for_selector(".app-shell", timeout=10000)
        page_off.wait_for_timeout(800)
        bar_hidden = page_off.evaluate("() => document.getElementById('offlineBar').hidden")
        print("offline title:", page_off.title(), "| offline bar hidden:", bar_hidden)
        assert "로톡" in page_off.title(), page_off.title()
        assert bar_hidden is False, "offline bar not shown"
        page_off.screenshot(path=os.path.join(OUT_DIR, "rotalk-pwa-preview-offline.png"))
        ctx_a.set_offline(False)
        # 다시 연결되면 입장 화면으로 돌아가지 않고 그대로 대화가 이어져야 한다
        page_off.reload(wait_until="networkidle")
        page_off.wait_for_selector(".msg-row", timeout=10000)
        modal_open = page_off.evaluate("() => document.getElementById('profileModal').classList.contains('open')")
        print("after reconnect: rows", page_off.locator(".msg-row").count(), "| join modal open:", modal_open)
        assert modal_open is False, "offline reload dropped the session"

        # 다크 모드 확인
        page_dark = ctx_a.new_page()
        page_dark.emulate_media(color_scheme="dark")
        page_dark.goto(BASE + "/", wait_until="networkidle")
        page_dark.wait_for_timeout(1200)
        page_dark.screenshot(path=os.path.join(OUT_DIR, "rotalk-pwa-preview-dark.png"))

        for name, pg in (("A", page_a), ("B", page_b)):
            # 오프라인 구간의 /api 503 은 의도된 응답이다
            errs = [e for e in pg.errors if "status of 503" not in e]
            if errs:
                print("console errors (%s):" % name, errs[:5])
            assert not errs, errs[:3]
        browser.close()

    # 두 장을 나란히 붙여 대표 미리보기 1장으로
    light = Image.open(os.path.join(OUT_DIR, "rotalk-pwa-preview-chat.png"))
    store = Image.open(os.path.join(OUT_DIR, "rotalk-pwa-preview-store.png"))
    gap = 40
    pad = 40
    W = light.width + store.width + gap + pad * 2
    H = max(light.height, store.height) + pad * 2
    canvas = Image.new("RGB", (W, H), (250, 248, 244))
    canvas.paste(light, (pad, pad))
    canvas.paste(store, (pad + light.width + gap, pad))
    canvas.save(os.path.join(OUT_DIR, "rotalk-pwa-preview.png"))
    print("preview written:", os.path.join(OUT_DIR, "rotalk-pwa-preview.png"))
    for name in ("rotalk-pwa-preview-chat.png", "rotalk-pwa-preview-store.png", "rotalk-pwa-preview-dark.png"):
        print(name, os.path.getsize(os.path.join(OUT_DIR, name)), "bytes")


if __name__ == "__main__":
    sys.exit(main())
