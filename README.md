# ROtalk · 로톡 — Android PWA 시제품

가족 전용 톡방 **로톡**을 피클(Pickle) 없이 단독으로 돌리는 안드로이드 PWA입니다.
안드로이드 크롬에서 **앱 설치**(홈 화면 추가)하면 주소창 없는 앱처럼 열립니다.

- **초대 코드(RO-XXXX)** 로만 들어옵니다. 코드 없이 처음 들어오면 새 방이 만들어지고, 그 방의 첫 초대 코드가 발급됩니다.
- 방에 들어온 **누구나** 새 초대 코드를 발급해 가족을 부를 수 있습니다.
- **방 인원수·참여자 목록·읽음 숫자는 화면에도 API 응답에도 없습니다.** 서버에 그런 값을 세는 테이블 자체를 두지 않았습니다.
- 텍스트 · 웹툰 이모티콘 4팩(24종) · 사진/동영상/파일(최대 20MB) 전송, 다크/라이트 모드, 오프라인 안내.

| 대화 화면 | 이모티콘 스토어 |
| --- | --- |
| ![대화](docs/preview-chat.png) | ![스토어](docs/preview-store.png) |

---

## 1. 바로 실행하기

```bash
cd rotalk-pwa
python3 -m pip install -r requirements.txt   # Flask 하나만 필요합니다
python3 server.py                             # http://localhost:8080
```

- 포트 바꾸기: `PORT=9000 python3 server.py`
- 데이터 위치 바꾸기: `DATA_DIR=/var/lib/rotalk python3 server.py` (기본: `./data`)
- 서버는 `0.0.0.0` 에 바인딩하므로 같은 와이파이의 폰에서도 열 수 있습니다.
  - PC 주소 확인: `hostname -I` → 폰 크롬에서 `http://192.168.x.x:8080`
  - 단, **앱 설치(설치형 PWA)** 는 `https://` 또는 `localhost` 에서만 동작합니다. 폰에서 설치까지 해 보려면 아래 무료 호스팅을 쓰세요.

## 2. 안드로이드 크롬에서 '앱 설치'

1. 안드로이드 크롬으로 로톡 주소(HTTPS)를 엽니다.
2. 오른쪽 위 **⋮ → 앱 설치**(또는 **홈 화면에 추가**)를 누릅니다.
   - 설치가 가능한 상태면 화면 위에 뜨는 **"앱 설치"** 안내 바의 버튼을 눌러도 됩니다.
   - 안내 바가 없으면 프로필(👤) 시트의 **"📲 앱 설치 · 홈 화면에 추가"** 를 누르면 크롬 메뉴 위치를 알려 줍니다.
3. 홈 화면의 **로톡** 아이콘으로 실행하면 주소창 없는 전체 화면 앱으로 열립니다(세로 고정).

설치 파일(APK)이 아니라 PWA이므로, 홈 화면 아이콘은 크롬이 해당 주소를 앱처럼 띄웁니다.
서버 주소가 바뀌면 다시 설치해야 합니다.

## 3. 무료 호스팅에 올려 가족과 함께 쓰기

### Render (무료 Web Service)

1. 이 `rotalk-pwa` 폴더를 GitHub 저장소에 올립니다.
2. Render → **New → Web Service** → 저장소 선택.
3. 설정
   - **Runtime**: Python
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python server.py`
   - **Environment**: `PYTHON_VERSION=3.12` (권장)
4. 배포가 끝나면 `https://<이름>.onrender.com` 주소가 나옵니다. `PORT` 는 Render가 자동으로 넣어 줍니다.

> 무료 플랜은 **영구 디스크가 없어** 재배포/재시작 때 `data/` 가 초기화됩니다.
> 대화를 계속 보관하려면 Render의 Persistent Disk를 붙이고 `DATA_DIR=/var/data` 로 지정하세요.

### Cloudtype

- **Python(Flask) 프로젝트**로 올리고 시작 명령을 `python server.py` 로 지정하거나,
- 저장소에 들어 있는 `Dockerfile` 로 **Docker 배포**를 선택하면 됩니다. (`PORT` 자동 주입, 공개 URL은 HTTPS)

### Docker로 직접

```bash
docker build -t rotalk-pwa .
docker run -p 8080:8080 -v rotalk-data:/data rotalk-pwa
```

### ⚠️ 초대 코드 주의

초대 코드를 아는 사람은 누구나 그 방에 들어올 수 있습니다. 가족에게만 코드를 전달하고,
코드가 새어 나간 것 같으면 방에 들어온 사람이 **초대 → 새 코드 발급**으로 새 코드를 만들어 쓰세요.
(이전 코드로 이미 들어온 사람은 계속 남아 있습니다. 시제품에는 내보내기 기능이 없습니다.)

## 4. 폴더 구조

```
rotalk-pwa/
├── server.py                  # Flask 백엔드 (세션·방·메시지·미디어·이모티콘)
├── stickers.py                # 이모티콘 카탈로그 (4팩 × 6표정)
├── requirements.txt           # Flask
├── Dockerfile · .dockerignore
├── README.md
├── static/
│   ├── index.html             # 앱 화면 전체 (HTML+CSS+JS 한 파일)
│   ├── manifest.webmanifest   # name "ROtalk · 로톡", standalone, portrait
│   ├── sw.js                  # 서비스 워커 (앱 셸 캐시, /api 네트워크 우선)
│   ├── offline.html           # 오프라인 안내
│   ├── robots.txt             # 검색 노출 차단
│   ├── icons/                 # icon-192, icon-512, maskable, apple-touch
│   └── stickers_img/          # 웹툰 이모티콘 24컷 (WebP)
├── tools/make_icons.py        # 아이콘 재생성 스크립트 (Pillow)
├── tests/
│   ├── test_api.py            # 서버를 임시로 띄워 API 왕복 76개 검사 후 종료
│   └── visual_check.py        # 390×844 실제 렌더링 + 미리보기 캡처
└── data/                      # 실행하면 생김 (SQLite + 업로드 파일)
```

## 5. 환경변수

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `PORT` | `8080` | HTTP 포트 |
| `HOST` | `0.0.0.0` | 바인딩 주소 |
| `DATA_DIR` | `./data` | SQLite(`rotalk.db`)와 `media/` 저장 위치 |

## 6. 데이터 · 백업

- 대화·사용자·세션·초대 코드: `data/rotalk.db` (SQLite, WAL)
- 사진·동영상·파일: `data/media/<media_id>/0000.bin …` (96KB 조각)
- 백업: 서버를 멈추고 `data/` 폴더를 통째로 복사
- 초기화: 서버를 멈추고 `data/` 폴더 삭제 후 재시작
- 세션 토큰은 DB에 **SHA-256 해시로만** 저장됩니다. DB가 유출돼도 토큰을 그대로 재사용할 수 없습니다.

## 7. 동작 방식 (API)

| 메서드 · 경로 | 하는 일 |
| --- | --- |
| `POST /api/session` | `{invite_code?, nickname, color}` → 새 방 생성 또는 초대 코드로 입장, `token` 발급 |
| `GET /api/me` | 내 닉네임·색 (인원 정보 없음) |
| `POST /api/join` | 내 닉네임·말풍선 색 변경 |
| `POST /api/invite` | 우리 방의 새 `RO-XXXX` 코드 발급 (입장한 누구나) |
| `POST /api/logout` | 이 기기의 세션 종료 |
| `GET /api/messages?after_id=` | 80건(최초) / `after_id` 이후 증분 |
| `POST /api/messages` | 텍스트 · 이모티콘(`sticker_id`) · 미디어 메시지 |
| `POST /api/media/init` → `/chunk` → `/complete` | 96KB 조각 업로드 (최대 20MB) |
| `GET /api/media/<id>/chunk/<n>` | 조각 다운로드 |
| `GET /api/stickers/packs` · `/mine` · `POST /grab` · `/drop` | 이모티콘 스토어·내 이모티콘 |

- 인증: `Authorization: Bearer <token>` (토큰은 브라우저 `localStorage` + HttpOnly 쿠키에 보관)
- 실시간성: 화면이 보일 때 **1.5초**, 다른 탭을 보는 동안 **5초** 간격으로 `after_id` 증분 조회
- 모든 `/api/*` 응답은 캐시하지 않습니다(`Cache-Control: no-store`).

## 8. 테스트

```bash
# API 왕복 검사 (서버를 임시 포트로 띄웠다가 반드시 종료합니다)
python3 tests/test_api.py

# 실제 렌더링 확인 + 미리보기 캡처 (Playwright 설치 필요)
PORT=8099 DATA_DIR=/tmp/rotalk-visual python3 server.py &
BASE_URL=http://127.0.0.1:8099 python3 tests/visual_check.py
```

검사 항목: 앱 셸·매니페스트·서비스 워커 200, 두 사람 입장/초대 코드 왕복, 인증 없는 접근 401,
`after_id` 증분, 인원·참여자·읽음 키 부재, 이모티콘 받기/전송, 파일 조각 왕복(원본 일치),
방 분리(다른 방에서 메시지·파일 접근 불가), 초대 코드 재발급, 프로필 변경, 로그아웃.

## 9. 알아 둘 점 (시제품)

- 푸시 알림은 없습니다. 앱을 열어 둔 동안 1.5초 폴링으로 새 메시지를 받습니다.
- 읽음 표시·입장 알림·인원 표시는 **의도적으로** 넣지 않았습니다(로톡의 원칙).
- 계정 비밀번호가 없는 구조입니다. 기기를 잃어버리면 그 기기의 토큰은 `POST /api/logout` 으로만 지울 수 있고, 새 기기에서는 초대 코드로 다시 입장하면 됩니다.
- Flask 개발 서버로도 가족 규모(수 명)에는 충분하지만, 더 많은 사람이 쓰려면 `gunicorn -w 1 --threads 8 server:app` 처럼 WSGI 서버를 쓰세요.
- 동영상 재생 코덱은 보는 브라우저의 지원 범위를 따릅니다(iOS 사파리는 일부 포맷 미지원).
