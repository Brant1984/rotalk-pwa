"""ROtalk PWA 아이콘 생성 — 오렌지 말풍선 'RO' 아이콘.

실행: python3 tools/make_icons.py
결과: static/icons/icon-192.png, icon-512.png, icon-maskable-512.png, apple-touch-icon.png
"""

import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "static", "icons")
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]

ORANGE_TOP = (255, 146, 82)
ORANGE_BOTTOM = (247, 94, 33)
BUBBLE = (255, 255, 255)
TEXT = (247, 94, 33)


def font(size):
    for path in FONT_CANDIDATES:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    raise SystemExit("bold font not found")


def gradient(size):
    img = Image.new("RGB", (size, size), ORANGE_BOTTOM)
    px = img.load()
    for y in range(size):
        t = y / max(1, size - 1)
        r = round(ORANGE_TOP[0] + (ORANGE_BOTTOM[0] - ORANGE_TOP[0]) * t)
        g = round(ORANGE_TOP[1] + (ORANGE_BOTTOM[1] - ORANGE_TOP[1]) * t)
        b = round(ORANGE_TOP[2] + (ORANGE_BOTTOM[2] - ORANGE_TOP[2]) * t)
        for x in range(size):
            px[x, y] = (r, g, b)
    return img


def bubble_layer(size, scale=1.0):
    """투명 레이어에 흰 말풍선 + 꼬리를 그린다. scale 로 안전 영역 여백을 만든다."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    w = size * 0.60 * scale
    h = size * 0.46 * scale
    cx, cy = size / 2, size * 0.50
    x0, y0 = cx - w / 2, cy - h / 2
    x1, y1 = cx + w / 2, cy + h / 2
    radius = h * 0.34
    d.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=BUBBLE)
    # 말풍선 꼬리 (왼쪽 아래)
    tail_w = w * 0.20
    tail_h = h * 0.34
    tx = x0 + w * 0.20
    d.polygon(
        [
            (tx, y1 - 2),
            (tx + tail_w, y1 - 2),
            (tx + tail_w * 0.15, y1 + tail_h),
        ],
        fill=BUBBLE,
    )
    # 부드러운 그림자
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        [x0, y0 + size * 0.012, x1, y1 + size * 0.012],
        radius=radius,
        fill=(120, 40, 10, 60),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(size * 0.012))
    return shadow, layer


def draw_icon(size, maskable=False):
    bg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = gradient(size).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=size * 0.22, fill=255
    )
    bg.paste(grad, (0, 0), mask)
    # maskable 아이콘은 중앙 80% 안전 영역 안에 그림을 둔다
    shadow, layer = bubble_layer(size, scale=0.82 if maskable else 1.0)
    bg = Image.alpha_composite(bg, shadow)
    bg = Image.alpha_composite(bg, layer)

    d = ImageDraw.Draw(bg)
    text = "RO"
    f_size = int(size * (0.23 if maskable else 0.27))
    f = font(f_size)
    box = d.textbbox((0, 0), text, font=f)
    tw, th = box[2] - box[0], box[3] - box[1]
    cy = size * 0.50
    d.text(
        (size / 2 - tw / 2 - box[0], cy - th / 2 - box[1] - size * 0.012),
        text,
        font=f,
        fill=TEXT,
    )
    return bg


def main():
    os.makedirs(OUT, exist_ok=True)
    for size in (192, 512):
        draw_icon(size).convert("RGB").save(
            os.path.join(OUT, "icon-%d.png" % size), optimize=True
        )
    draw_icon(512, maskable=True).convert("RGB").save(
        os.path.join(OUT, "icon-maskable-512.png"), optimize=True
    )
    draw_icon(180).convert("RGB").save(
        os.path.join(OUT, "apple-touch-icon.png"), optimize=True
    )
    print("icons written to", OUT)


if __name__ == "__main__":
    main()
