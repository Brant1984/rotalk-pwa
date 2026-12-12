# ROtalk · 로톡 — Android PWA (v2.0.0)

가족 전용 톡방 **로톡**을 피클(Pickle) 없이 단독으로 돌리는 안드로이드 PWA입니다.
안드로이드 크롬에서 **앱 설치**(홈 화면 추가)하면 주소창 없는 앱처럼 열립니다.

![로톡 v2 — 대화·설정·새 버전 안내](docs/preview-v2.png)

*(왼쪽부터: 헤더에 알림(🔔)·설정(⚙️)이 추가된 대화 화면, 설정 시트의 버전·업데이트 확인, 새 배포를 알아채고 뜨는 안내 바)*

- **초대 코드(RO-XXXX)** 로만 들어옵니다. 코드 없이 처음 들어오면 새 방이 만들어지고, 그 방의 첫 초대 코드가 발급됩니다.
- 방에 들어온 **누구나** 새 초대 코드를 발급해 가족을 부를 수 있습니다.
- **방 인원수·참여자 목록·읽음 숫자는 화면에도 API 응답에도 없습니다.** 서버에 그런 값을 세는 테이블 자체를 두지 않았습니다.
- 텍스트 · 웹툰 이모티콘 4팩(24종) · 사진/동영상/파일(최대 20MB) · **새 메시지 알림** · 다크/라이트 모드 · 오프라인 안내.

## v2 에서 달라진 점 (2026-12-12)

1. **외부 무료 PostgreSQL 지원** — `DATABASE_URL` 이 있으면 PostgreSQL, 없으면 로컬 SQLite. 같은 코드가 두 곳에서 그대로 돕니다.
2. **첨부파일까지 DB에 저장** — 렌더(Render) 무료 서버는 재시작하면 로컬 디스크가 지워집니다. 그래서 사진·동영상·파일 조각(96KB)을 `media_chunks` 테이블(BLOB/BYTEA)에 넣어 **서버를 다시 켜도 그대로** 남습니다.
3. **새 메시지 푸시 알림 + 알림 끄기** — VAPID 키를 서버가 처음 실행할 때 자동으로 만들어 DB에 보관합니다(환경변수에 넣지 않아도 됨). 헤더의 **🔔/🔕 버튼 한 번**으로 켜고 끕니다(무음).
4. **자동 업데이트** — 새 배포를 알아채면 앱이 새 버전으로 넘어가고, 상단에 **"새 버전 · 지금 업데이트"** 안내가 뜹니다. 설정(⚙️)에 현재 버전과 **업데이트 확인** 버튼이 있습니다.

---

## 1. 바로 실행하기 (내 컴퓨터)

```bash
cd rotalk-pwa
python3 -m pip install -r requirements.txt
python3 server.py                             # http://localhost:8080
```

- 포트 바꾸기: `PORT=9000 python3 server.py`
- 데이터 위치: `DATA_DIR=/var/lib/rotalk` (기본 `./data`)
- 서버는 `0.0.0.0` 에 바인딩하므로 같은 와이파이의 폰에서도 열 수 있습니다.
  (`hostname -I` 로 PC 주소 확인 → 폰 크롬에서 `http://192.168.x.x:8080`)
- 다만 **앱 설치(설치형 PWA)와 알림**은 `https://` 또는 `localhost` 에서만 동작합니다.

## 2. 외부 무료 PostgreSQL 연결 (권장)

Render 무료 서버는 재시작·재배포 때 로컬 디스크가 지워집니다. 무료 PostgreSQL(Neon·Supabase 등)을 붙이면 대화·첨부파일이 계속 남습니다.

### Neon 으로 5분에 끝내기

1. <https://neon.tech> 가입 → **Create project** (무료 플랜, 리전은 Singapore 나 Tokyo 추천).
2. 프로젝트 화면의 **Connection string** 을 복사합니다. 모양은 이렇습니다.
   ```
   postgresql://neondb_owner:비밀번호@ep-cool-name-123456.ap-southeast-1.aws.neon.tech/neondb?sslmode=require
   ```
3. Render(또는 쓰는 호스팅) → **Environment** 에 추가
   - `DATABASE_URL` = 위에서 복사한 문자열 **그대로**
4. 저장하면 서비스가 다시 시작되고, 앱 **설정(⚙️) → 데이터 저장소** 가 **"외부 DB (PostgreSQL)"** 로 바뀝니다.

- 서버는 첫 실행 때 필요한 테이블을 스스로 만듭니다(`CREATE TABLE IF NOT EXISTS`). 따로 SQL 을 돌릴 필요가 없습니다.
- `postgres://` 로 시작하는 문자열도 그대로 받습니다(자동으로 `postgresql://` 로 바꿔 씁니다).
- `?sslmode=require` 가 없어도 원격 호스트면 SSL 을 기본으로 켭니다(Neon·Supabase 필수 조건).
- 접속 문자열은 **어떤 화면·응답에도 나오지 않습니다**(앱에는 "외부 DB(PostgreSQL)" 이라는 표시만).
- 드라이버는 `psycopg[binary]` 를 쓰고, 바이너리 휠이 없는 환경에서는 같은 코드가 자동으로 `pg8000`(순수 파이썬)으로 내려갑니다. 둘 다 C 컴파일이 필요 없습니다.

> 이미 SQLite(`data/rotalk.db`)로 쓰던 서버에 `DATABASE_URL` 을 넣으면 **새 DB는 빈 상태로 시작**합니다.
> 기존 대화를 옮기려면 옮기기 전에 `data/rotalk.db` 를 백업해 두세요.

## 3. 무료 호스팅(Render)에 올리기

1. 이 폴더의 파일을 GitHub 저장소에 올립니다. (GitHub 웹 → **Add file → Upload files** 로 끌어다 놓으면 됩니다. 압축을 푼 파일이 저장소 최상위에 오도록)
2. Render → **New → Web Service** → 저장소 선택
   - **Runtime**: Python
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python server.py`
   - **Environment**: `PYTHON_VERSION=3.12`, `DATABASE_URL`(2번 항목), 필요하면 `ROTALK_APP_VERSION`
3. 배포가 끝나면 `https://<이름>.onrender.com` 주소가 나옵니다. `PORT` 는 Render 가 자동으로 넣어 줍니다.

### Docker 로 직접

```bash
docker build -t rotalk-pwa .
docker run -p 8080:8080 -v rotalk-data:/data rotalk-pwa
```

## 4. 새 메시지 알림 (Web Push)

- 앱 헤더의 **🔕 버튼**을 누르면 브라우저가 권한을 묻고, 허용하면 그 기기가 구독으로 등록됩니다.
  - 버튼이 **🔔** 로 바뀌면 알림 켜짐, **🔕** 면 꺼짐(무음)입니다. 설정(⚙️) 안의 스위치도 같은 동작입니다.
- 알림은 **보낸 사람을 뺀** 그 방의 알림 켜진 기기로만 갑니다.
  - 제목: 보낸 사람 닉네임 / 내용: 메시지 미리보기(이모티콘·사진·동영상·파일은 "이모티콘을 보냈습니다" 처럼)
  - 알림을 누르면 로톡이 열리고 그 대화로 이동합니다.
  - 앱을 **보고 있는 동안**에는 OS 알림을 띄우지 않습니다(화면에 이미 보임). 다른 앱을 보거나 화면이 꺼져 있으면 뜹니다.
- **VAPID 키**(푸시 서명 키)는 서버가 처음 실행할 때 자동으로 만들어 `app_settings` 테이블에 저장하고 계속 재사용합니다. 직접 넣고 싶으면 `VAPID_PRIVATE_KEY`/`VAPID_PUBLIC_KEY` 환경변수로 덮어쓸 수 있습니다.
- 알림에는 **인원수·참여자·읽음 정보가 들어가지 않습니다.**
- 안드로이드 크롬은 **홈 화면에 설치한 PWA**에서 알림이 가장 안정적으로 동작합니다. (설치 후 첫 실행에서 알림을 켜세요)

## 5. 업데이트 (버전 · 지금 업데이트)

- 서버는 `GET /api/version` 으로 `version`(예: `2.0.0`)과 `build`(정적 파일 해시 8자리)를 알려 줍니다.
- 앱은 열 때 · 5분마다 · 화면으로 돌아올 때 버전을 확인합니다.
  - 새 배포를 알아채면 상단에 **"새 버전 v2.0.x이 준비됐어요 · [지금 업데이트]"** 안내가 뜨고, 설정(⚙️) 버튼에 빨간 점이 붙습니다.
  - 앱을 보고 있지 않을 때는 **조용히 새 버전으로 새로고침**합니다. (같은 배포에서 되풀이하지 않도록 1회 제한)
- 설정(⚙️) → **업데이트 확인** 버튼
  - 새 버전이 있으면 캐시를 지우고 서비스 워커를 갱신한 뒤 새로고침합니다.
  - 이미 최신이면 **"이미 최신 버전(v2.0.0)입니다"** 라고 알려 줍니다.
- 서비스 워커는 새 배포를 받으면 `skipWaiting` + `clients.claim` 으로 **즉시 활성화**되고, 이전 캐시(`rotalk-shell-v1`)는 지웁니다.
- 버전을 코드 수정 없이 올리려면 `ROTALK_APP_VERSION=2.0.1` 환경변수를 쓰면 됩니다(빌드 해시도 함께 바뀝니다).

## 6. 안드로이드 크롬에서 '앱 설치'

1. 안드로이드 크롬으로 로톡 주소(HTTPS)를 엽니다.
2. 오른쪽 위 **⋮ → 앱 설치**(또는 **홈 화면에 추가**).
   - 화면 위 **"앱 설치"** 안내 바, 또는 프로필(👤)/설정(⚙️) 시트의 **"📲 앱 설치"** 를 눌러도 됩니다.
3. 홈 화면의 **로톡** 아이콘으로 실행하면 주소창 없는 전체 화면 앱으로 열립니다(세로 고정).

## 7. 폴더 구조

```
rotalk-pwa/
├── server.py                  # Flask 백엔드 (세션·방·메시지·미디어·이모티콘·알림·버전)
├── db.py                      # DB 계층 (PostgreSQL ↔ SQLite, 스키마, 연결 풀)
├── push.py                    # VAPID 키 자동 생성·보관, Web Push 발송
├── stickers.py                # 이모티콘 카탈로그 (4팩 × 6표정)
├── requirements.txt           # Flask · psycopg[binary] · pywebpush · cryptography
├── Dockerfile · .dockerignore
├── README.md
├── static/
│   ├── index.html             # 앱 화면 전체 (HTML+CSS+JS 한 파일)
│   ├── manifest.webmanifest   # name "ROtalk · 로톡", standalone, portrait
│   ├── sw.js                  # 서비스 워커 (앱 셸 캐시 · push · 알림 클릭 · 즉시 활성화)
│   ├── offline.html · robots.txt
│   ├── icons/                 # icon-192, icon-512, maskable, apple-touch
│   └── stickers_img/          # 웹툰 이모티콘 24컷 (WebP)
├── tools/make_icons.py
├── tests/
│   ├── test_api.py            # 서버를 띄워 API 158개 검사 (SQLite/PostgreSQL 겸용)
│   ├── test_db.py             # DB 계층·PostgreSQL SQL 문법 검증(pglast)
│   ├── test_push.py           # VAPID·발송 필터·푸시 암호화 검증
│   └── visual_check.py        # 390×844 실제 렌더링 + 미리보기 캡처
└── data/                      # SQLite 로 돌릴 때 생김 (첨부파일은 DB 안에)
```

## 8. 환경변수

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `PORT` | `8080` | HTTP 포트 (Render 가 자동 주입) |
| `HOST` | `0.0.0.0` | 바인딩 주소 |
| `DATA_DIR` | `./data` | SQLite 파일 위치 (`DATABASE_URL` 이 있으면 쓰지 않음) |
| `DATABASE_URL` | (없음) | `postgresql://...` — 있으면 PostgreSQL 사용 |
| `ROTALK_APP_VERSION` | `2.0.0` | 앱 버전 표시·업데이트 판단에 쓰는 값 |
| `VAPID_PRIVATE_KEY` | (자동) | base64url(32바이트). 없으면 서버가 만들어 DB에 저장 |
| `VAPID_PUBLIC_KEY` | (자동) | base64url(65바이트). 개인키에서 유도 가능 |
| `ROTALK_VAPID_SUBJECT` | `mailto:rotalk-pwa@example.com` | 푸시 서비스에 알려 줄 연락처(메일 주소) |

## 9. 데이터 · 백업

- 대화·사용자·세션·초대 코드·**첨부파일 조각**·알림 구독·VAPID 키: **DB 안에** 있습니다.
  - PostgreSQL: `DATABASE_URL` 이 가리키는 DB (Neon 이면 자동 백업·복구 기능이 있습니다)
  - SQLite: `data/rotalk.db` 한 파일 (첨부파일도 이 파일 안, `data/media/` 없음)
- 초기화: 테이블을 지우거나 `DATA_DIR` 폴더를 지우고 재시작
- 세션 토큰은 DB에 **SHA-256 해시로만** 저장됩니다. DB가 유출돼도 토큰을 그대로 재사용할 수 없습니다.
- 파일 하나(사진 1장)는 96KB 조각 여러 행으로 나뉘어 저장됩니다(최대 20MB = 214행).

## 10. 동작 방식 (API)

| 메서드 · 경로 | 하는 일 |
| --- | --- |
| `POST /api/session` | `{invite_code?, nickname, color}` → 새 방 생성 또는 초대 코드로 입장, `token` 발급 |
| `GET /api/me` | 내 닉네임·색 (인원 정보 없음) |
| `POST /api/join` | 내 닉네임·말풍선 색 변경 |
| `POST /api/invite` | 우리 방의 새 `RO-XXXX` 코드 발급 (입장한 누구나) |
| `POST /api/logout` | 이 기기의 세션(+그 기기 알림 구독) 종료 |
| `GET /api/messages?after_id=` | 80건(최초) / `after_id` 이후 증분 |
| `POST /api/messages` | 텍스트 · 이모티콘(`sticker_id`) · 미디어 메시지 → 저장 후 백그라운드 푸시 |
| `POST /api/media/init` → `/chunk` → `/complete` | 96KB 조각 업로드 (최대 20MB, 조각은 DB 저장) |
| `GET /api/media/<id>/chunk/<n>` | 조각 다운로드 (DB에서 읽음) |
| `GET /api/stickers/packs` · `/mine` · `POST /grab` · `/drop` | 이모티콘 스토어·내 이모티콘 |
| `GET /api/version` | `{version, build, storage, push}` — 업데이트 판단용 (`no-store`) |
| `GET /api/load` · `GET /api/healthz` | 앱 초기값 · 상태 확인(DB까지 확인) |
| `GET /api/push/key` | 브라우저에 줄 VAPID 공개키 |
| `GET /api/push/status` | `{subscribed, muted}` (내 기기 기준) |
| `POST /api/push/subscribe` | 브라우저 구독 저장/갱신 (알림 켜기) |
| `POST /api/push/mute` | `{muted: true/false}` — 알림 끄기(무음)/켜기 |
| `POST /api/push/unsubscribe` | 구독 삭제 |

- 인증: `Authorization: Bearer <token>` (토큰은 브라우저 `localStorage` + HttpOnly 쿠키)
- 실시간성: 화면이 보일 때 **1.5초**, 다른 탭을 보는 동안 **5초** 간격으로 `after_id` 증분 조회
- 모든 `/api/*` 응답은 캐시하지 않습니다(`Cache-Control: no-store`).
- DB 오류가 나면 503 + 안내 문구를 돌려주고, 앱은 연결이 돌아오면 자동으로 이어집니다.

## 11. 테스트

```bash
python3 tests/test_api.py        # API 158개 (임시 서버를 띄웠다 반드시 종료)
python3 tests/test_db.py         # DB 계층 + PostgreSQL SQL 문법(pglast)
python3 tests/test_push.py       # VAPID·발송 필터·푸시 암호화 왕복
python3 tests/visual_check.py    # 390×844 렌더링 + 미리보기 캡처(downloads/)
```

- **PostgreSQL 모드로 같은 API 검사를 돌리려면** (테스트 전용 DB에 대고 실행 — 시작할 때 테이블을 지웁니다):
  ```bash
  ROTALK_TEST_DATABASE_URL='postgresql://...' python3 tests/test_api.py
  ```
- `test_push.py` 는 `127.0.0.1` 에 **가짜 푸시 서버**를 띄워 실제 발송 본문을 받아 복호화합니다. 브라우저(FCM) 없이도 "무엇이 보내졌는지" 확인할 수 있습니다.
- 검사 항목: 앱 셸·매니페스트·서비스 워커(push/알림클릭/즉시활성화) · 두 사람 입장/초대 코드 · 인증 401 ·
  `after_id` 증분 · 인원·참여자·읽음 키 부재 · 이모티콘 · 파일 조각 왕복(원본 일치) · 조각이 DB에 있는지 ·
  방 분리 · **서버 재시작 후 세션·대화·첨부파일 유지** · 버전/빌드 · **VAPID 자동 생성·DB 보관** ·
  구독·음소거·해제 · **푸시 발송 대상(본인 제외·음소거 제외·방 분리)** · 410 구독 정리 · 로그아웃.

## 12. 알아 둘 점

- **Render 무료 플랜은 15분쯤 미사용이면 잠듭니다.** 잠든 동안에는 새 메시지 푸시가 전달되지 않고, 앱을 열면 깨어나면서 대화가 이어집니다. 알림이 항상 필요하면 유료 인스턴스나 주기적 깨우기(ping)를 쓰세요.
- **Neon 무료 플랜**은 5분쯤 미사용이면 일시 정지합니다. 첫 요청에서 1초 안팎 기다린 뒤 정상 동작합니다(서버가 미리 확인 쿼리를 보냅니다).
- iOS 사파리는 16.4+ 에서 홈 화면에 추가한 경우에만 푸시가 옵니다(주 사용 기기는 안드로이드).
- 푸시 알림은 서버가 살아 있어야 나갑니다. 서버가 503(DB 연결 실패)이면 알림도 나가지 않습니다.
- 초대 코드를 아는 사람은 누구나 그 방에 들어올 수 있습니다. 코드가 샌 것 같으면 **초대 → 새 코드 발급**으로 바꾸고, 나간 코드는 더 이상 쓰지 마세요(이미 들어온 사람은 남습니다 — 내보내기 기능은 없습니다).
- 계정 비밀번호가 없는 구조입니다. 기기를 잃어버리면 그 기기 토큰은 `POST /api/logout` 으로만 지울 수 있고, 새 기기에서는 초대 코드로 다시 입장하면 됩니다.
- Flask 개발 서버로도 가족 규모(수 명)에는 충분합니다. 더 많은 사람이 쓰려면 `gunicorn -w 1 --threads 8 server:app` 처럼 WSGI 서버를 쓰세요(연결 풀은 6개까지 엽니다).
- 동영상 재생 코덱은 보는 브라우저의 지원 범위를 따릅니다.
