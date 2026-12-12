"""로톡 이모티콘 스토어 카탈로그.

AI 웹툰 작가 4명이 각자 6가지 표정(사랑·응원·웃음·최고·놀람·잘자)을 출품한다.
그림은 작가별 손그림 일러스트를 256×256 투명 WebP로 잘라 둔 정적 파일
(stickers_img/<pack>_<expr>.webp)이며, /api/stickers/img/<pack>/<expr> 로 서빙한다.
여기에는 작가·작품 정보와 카드 색상만 둔다 (팩당 약 250바이트).
"""

from datetime import date, timedelta

# 표정 키와 이름 — 스티커 id는 "<pack_key>:<expr_key>"
EXPRESSIONS = [
    ("love", "사랑"),
    ("cheer", "응원"),
    ("laugh", "웃음"),
    ("best", "최고"),
    ("wow", "놀람"),
    ("sleep", "잘자"),
]
EXPR_KEYS = [e[0] for e in EXPRESSIONS]

# 웹툰 그림체 4팩 — 캐릭터 그림은 stickers_img/ 의 정적 WebP 가 담당한다.
PACKS = [
    {
        "key": "gom",
        "author": "댕댕이툰",
        "title": "콩이 강쥐",
        "desc": "사람이 되고 싶은 시바견 콩이의 하루. 킹받지만 결국 사랑스러운 개그 일상툰.",
        "tags": ["#강쥐", "#개그", "#일상툰"],
        "c1": "#F6C88A", "c2": "#FFE7C2", "c3": "#E8663C", "ink": "#4A3226",
    },
    {
        "key": "nyang",
        "author": "까칠냥툰",
        "title": "치즈냥의 하루",
        "desc": "까칠한 척하다가 결국 다정해지는 치즈 태비. 츤데레 리액션 총집합.",
        "tags": ["#까칠", "#츤데레", "#냥이"],
        "c1": "#FFD98A", "c2": "#FFF1C9", "c3": "#E98A3C", "ink": "#4A3A22",
    },
    {
        "key": "tokki",
        "author": "오늘도툰",
        "title": "로톡이의 하루",
        "desc": "가족 톡방 전용 공감 제왕 로톡이. 민트 후드 입고 매일 쓰는 리액션.",
        "tags": ["#공감", "#가족톡방", "#일상"],
        "c1": "#A9E3C0", "c2": "#DAF5E5", "c3": "#3E9E6B", "ink": "#22402F",
    },
    {
        "key": "peng",
        "author": "병맛공장",
        "title": "펭귄 셀",
        "desc": "B급 병맛 에너지 충전 펭귄. 표정 없는 척하다 터지는 킹받는 리액션.",
        "tags": ["#병맛", "#B급", "#리액션"],
        "c1": "#7FA7D9", "c2": "#C9DCF2", "c3": "#D6453E", "ink": "#1C2434",
    },
]

CATALOG_VERSION = "2026-12-11.3"

_PACK_BY_KEY = {p["key"]: p for p in PACKS}
_VALID_IDS = {f"{p['key']}:{e}" for p in PACKS for e in EXPR_KEYS}

# 이번 주 신작 표시 팩 수
NEW_PER_WEEK = 2


def week_no(day=None):
    """ISO 주차 — 신작 순환의 기준."""
    d = day or date.today()
    return d.isocalendar()[1]


def new_pack_keys(day=None):
    """이번 주 신작 2팩. 매주 2칸씩 돌아가며 두 주에 한 번꼴로 모든 작가가 신작이 된다."""
    d = day or date.today()
    monday = d - timedelta(days=d.weekday())
    n = len(PACKS)
    start = ((monday.toordinal() // 7) * NEW_PER_WEEK) % n
    return {PACKS[(start + i) % n]["key"] for i in range(NEW_PER_WEEK)}


def has_image(pack_key, expr_key):
    return pack_key in _PACK_BY_KEY and expr_key in EXPR_KEYS


def catalog(day=None):
    """화면에 바로 그릴 수 있는 최소 카탈로그."""
    fresh = new_pack_keys(day)
    packs = []
    for p in PACKS:
        packs.append({
            "key": p["key"],
            "author": p["author"],
            "title": p["title"],
            "desc": p["desc"],
            "tags": p["tags"],
            "c1": p["c1"], "c2": p["c2"], "c3": p["c3"], "ink": p["ink"],
            "new": p["key"] in fresh,
        })
    return {
        "version": CATALOG_VERSION + "-W" + str(week_no(day)),
        "week": week_no(day),
        "img_ext": "webp",
        "expr": [[k, label] for k, label in EXPRESSIONS],
        "packs": packs,
    }


def pack_keys():
    return [p["key"] for p in PACKS]


def is_valid_pack(key):
    return key in _PACK_BY_KEY


def is_valid_sticker(sticker_id):
    """메시지에 저장할 수 있는 짧은 id인지 확인한다 (예: 'gom:love')."""
    return sticker_id in _VALID_IDS


def sticker_label(sticker_id):
    pack_key, _, expr_key = sticker_id.partition(":")
    for k, label in EXPRESSIONS:
        if k == expr_key:
            return f"{_PACK_BY_KEY[pack_key]['title']} · {label}"
    return sticker_id
