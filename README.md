# GSES Notice Bot

[![CI](https://github.com/concrete-sangminlee/gsestest/actions/workflows/ci.yml/badge.svg)](https://github.com/concrete-sangminlee/gsestest/actions/workflows/ci.yml)
[![Notice Bot](https://github.com/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml/badge.svg)](https://github.com/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml)

서울대학교 대학원 세 곳의 게시판 7개를 지켜보다가 새 글·마감·세미나 일정을 Slack 으로 알려 주는 봇입니다.

| 사이트 | 게시판 (`GSES_BOARDS` 키) | 읽는 방법 |
|---|---|---|
| **환경대학원** [gses.snu.ac.kr](https://gses.snu.ac.kr) | 📢 공지사항 `notice` · 🎤 세미나 및 강연 `seminars` · 🎓 입학안내 `admissions` · 📰 새소식 `news` | 게시판 HTML |
| **협동과정 인공지능전공** [gsai.snu.ac.kr](https://gsai.snu.ac.kr) | 🤖 AI협동과정 공지 `gsai` (사이트 전체 글, 분류 표시) | WordPress RSS + 게시판 HTML |
| **AI대학원** [snuai.snu.ac.kr](https://snuai.snu.ac.kr) | 🧠 AI대학원 공지사항 `snuai` · 📐 AI대학원 계약학과 `snuai_contract` | KBoard 게시판 HTML |

GitHub Actions 위에서 서버 없이 무료로 돌아갑니다.

| 문서 | 내용 |
|---|---|
| **README** (이 문서) | 무엇을 하는지, 빠른 시작, 받게 되는 알림, 설정 |
| [운영 가이드](docs/OPERATIONS.md) | 실행 간격 확보(대기 타이머 릴레이·외부 cron), 생존 신호, 상태 관리, 문제 해결 |
| [동작 방식](docs/HOW_IT_WORKS.md) | 새 글 판정, 마감·행사 추출 규칙, 변경 감지, 주간 브리핑, 캘린더, AI 요약 |
| [개발 가이드](docs/DEVELOPMENT.md) | 로컬 실행, CLI, 테스트, 코드 구조, 추출 규칙 고치는 법 |
| [변경 이력](CHANGELOG.md) | v1 부터 지금까지 |

## 주요 기능

**알림**

| | |
|---|---|
| 📋 **새 글 카드** | 전체 제목, 분류, 등록일, 본문 미리보기, 첨부파일 목록, 이미지 공지 썸네일 |
| ⏰ **마감 리마인더** | 본문의 `11. 27.(금) 17:00까지` 를 찾아 카드에 `D-22` 표시, 전날 아침 `내일 마감` 알림 |
| 🕒 **세미나·행사** | 일시·장소를 읽어 카드에 표시, 전날 아침 `내일 행사` 알림 |
| ✏️ **변경 감지** | 제목이 바뀌거나, 본문만 고쳐 마감·행사 일정이 바뀌거나 취소돼도 알림 |
| 🔁 **같은 공지 묶기** | 여러 사이트에 올라온 같은 제목의 공지를 서로 연결, 마감까지 같으면 리마인더는 한 번만 |
| 🗓 **주간 브리핑** | 매주 월요일 아침: 앞으로 7일 마감·행사 + 지난 7일 새 글 |
| 📎 **첨부 문서 읽기** | 본문에 날짜가 없으면 첨부한 HWP·PDF 안내문에서 마감·행사를 찾아 출처와 함께 표시 |
| 📋 **일정 페이지** | [다가오는 마감·행사·최근 글 표](https://github.com/concrete-sangminlee/gsestest/tree/bot-state). Slack 없이 누구나 볼 수 있음 |
| 📆 **캘린더 구독 · RSS** | 마감·행사 `.ics` 캘린더와 새 글 Atom 피드 |

**맞춤 설정** (선택)

| | |
|---|---|
| 🔥 **키워드** | 장학·등록금 등은 강조 + `@here` 멘션, 셔틀버스 등은 제외 |
| 🔀 **채널 나누기** | 게시판·사이트마다 다른 Slack 채널로 보내기 |
| 🤖 **AI 2줄 요약** | `ANTHROPIC_API_KEY` 를 넣으면 Claude 가 요약·대상·할 일을 카드에 표시 |

**안정성**

| | |
|---|---|
| 🔎 **빠짐없이, 한 번씩** | 글 번호 순서가 아니라 '본 적 있는 글' 기록으로 판정하고, 전송에 성공할 때마다 저장해 중복 없이 이어서 전송 |
| 🛡️ **알림 폭탄 방지** | 최초 실행·게시판 추가 시 기준점만 기록, 한 번에 너무 많은 글은 '외 N건' 으로 요약 |
| 🚨 **장애 감시** | 연속 수집 실패 시 장애 알림, 복구되면 복구 알림. 외부 생존 신호(healthchecks.io 등)도 지원 |
| 🔋 **멈추지 않는 실행** | 60일 비활성 자동 중지 방지, 실행이 비면 Watchdog 이 대신 실행, [대기 타이머 릴레이](docs/OPERATIONS.md#대기-타이머-릴레이-권장-1분-설정)로 약 27분 간격 유지 |

## 빠른 시작

1. **Slack Incoming Webhook 발급**: Slack App 생성 → Incoming Webhooks 활성화 → 채널 선택 → URL 복사
2. **Secret 등록**: 저장소 **Settings → Secrets and variables → Actions → New repository secret**
   - `SLACK_WEBHOOK_URL` = 발급받은 URL
3. **(선택) Variables 등록**: 같은 화면의 **Variables** 탭에서 아래 설정값을 추가
4. **Actions** 탭에서 워크플로를 켜고 `mode: ping` 으로 테스트
5. **(권장) 실행 간격 확보**: GitHub 예약 실행은 하루 몇 번만 돌 때가 많습니다. **Settings → Environments → New environment** →
   이름 `bot-chain` → **Wait timer** `25` 분 → 저장. 이것만으로 약 27분 간격으로 돕니다
   ([자세히](docs/OPERATIONS.md#대기-타이머-릴레이-권장-1분-설정)).

> Webhook URL 은 절대 코드/README 에 커밋하지 마세요.

## 받게 되는 알림

게시판마다 고유 색상의 카드로, 새 글이 여러 개면 한 메시지에 최대 8건씩 묶어 보냅니다.

```
📢  공지사항 · 새 글 2건
🏫 서울대학교 환경대학원 · 🕐 2026.11.04 (수) 13:30 KST
@here 🔥 주요 키워드 공지 — `논문`
┃ 「SNU Commons 중앙도서관 융합 미디어 작품 공모전(제2회)」개최 안내          [열기]
┃ `대학원 알림` · 🗓 2026.11.04 (수) · 👀 10
┃ 중앙도서관에서 SNU Commons의 비전에 따라 … 공모전(제2회)」을 개최합니다.
┃ ─────────────────────────────────────────────
┃ 🔥 [환경관리학과] 2026-2 환경관리학과 석사논문 프로포절 공고 / Thesis …   [열기]
┃ 📌 상단 고정 · `학사 논문` · 🗓 2026.11.02 (월) · 👀 95 · 📎 2
┃ ⏰ D-23 · 11.27 (금) 17:00 — 논문 프로포절 신청서 제출  · 📅 캘린더
┃ ⏰ D-30 · 12.04 (금) 17:00 — 사유서 제출일
┃ ⏰ D-35 · 12.09 (수) 17:00 — 프로포절 원고 제출
┃ 외 1건
┃ 🤖 2026-2 환경관리학과 석사논문 프로포절 일정 안내 … (AI 요약, 없으면 본문 미리보기)
┃ 📎 [붙임1] (양식) 석사논문 프로포절.zip (92 KB) · [붙임2] … (42 KB) (원문에서 내려받기)
┃ [📋 공지사항 전체 보기]
┃ 🤖 GSES Notice Bot · 서울대학교 게시판 자동 알림
```

- 첨부파일은 이름과 크기만 표시합니다. 사이트가 다운로드 시 같은 사이트 Referer 를 요구해서, Slack 에서 직접 링크하면 404 가 나기 때문입니다.
- 본문이 거의 없는 이미지 공지(예: 자료실 운영 시간표)는 이미지를 함께 보여 줍니다. Slack 이 이미지를 못 가져오면 자동으로 이미지 없이 다시 보냅니다.

| 알림 | 언제 |
|---|---|
| 📢 새 글 카드 | 새 글이 올라온 뒤 첫 실행 (게시판별 색상, 마감·세미나 일시 포함) |
| ⏰ 마감 리마인더 | 마감 전날 08시 이후 첫 실행 (`GSES_REMINDER_DAYS` 로 D-3·당일 추가) |
| 🕒 행사 리마인더 | 세미나·설명회 전날 08시 이후 첫 실행 |
| 📅 / 🕒 일정 변경 | 본문 수정으로 마감이 바뀌거나 행사가 취소·변경되면 |
| ✏️ 제목 변경 | `…안내` → `…안내(연장)` 처럼 제목이 바뀌면 |
| 📅 마감 추가 | 날짜가 없던 글에 나중에 마감이 생기면 |
| 🗑️ 내려간 공지 | 일정이 남은 글이 게시판에서 삭제되면 (리마인더 중지) |
| 🗓 주간 브리핑 | 매주 월요일 08시 이후 첫 실행: 앞으로 7일 마감·행사 + 지난 7일 새 글 |
| 🚨 / ✅ 장애·복구 | 연속 3회 수집 실패 시 한 번, 복구되면 한 번 |

## 캘린더 구독 · RSS

매 실행 후 `bot-state` 브랜치에 아래 파일이 함께 커밋됩니다 (내용이 바뀔 때만).

| 파일 | 구독 주소 |
|---|---|
| 마감 캘린더 | `https://raw.githubusercontent.com/concrete-sangminlee/gsestest/bot-state/deadlines.ics` |
| 세미나·행사 캘린더 | `https://raw.githubusercontent.com/concrete-sangminlee/gsestest/bot-state/events.ics` |
| 새 글 피드 (Atom) | `https://raw.githubusercontent.com/concrete-sangminlee/gsestest/bot-state/feed.xml` |

- **Google Calendar**: 왼쪽 *다른 캘린더 +* → *URL로 추가* → 위 `.ics` 주소. 또는 주간 브리핑의 **📅 마감 캘린더 구독** 버튼.
- **Apple 캘린더**: *파일 → 새로운 캘린더 구독* → 같은 주소. 마감 하루 전 알림(VALARM)이 들어 있습니다.
- 시각이 있는 마감은 30분 일정(마감 30분 전~마감), 날짜만 있는 마감은 종일 일정으로 들어갑니다.
- 키워드 필터(`GSES_INCLUDE/EXCLUDE_KEYWORDS`)는 캘린더·피드에도 똑같이 적용됩니다.
- 카드·리마인더의 `📅 캘린더` 링크는 그 마감 하나만 Google Calendar 에 바로 추가합니다.
- 지난 마감·행사도 **30일 동안** 캘린더에 남습니다 (바로 사라지지 않음). 주간 브리핑과 `ping` 에 행사 캘린더 구독 버튼도 있습니다.

## 설정

Secrets 는 **Secrets** 탭, 나머지는 **Variables** 탭에 등록합니다. 로컬에서는 `.env` 를 씁니다 (`cp env.example .env`).

| 이름 | 위치 | 기본값 | 설명 |
|---|---|---|---|
| `SLACK_WEBHOOK_URL` | Secret | — | **필수**(또는 Bot Token). Incoming Webhook URL |
| `SLACK_BOT_TOKEN` | Secret | — | Webhook 대신 `chat.postMessage` 사용 (`chat:write`, 봇을 채널에 초대) |
| `SLACK_CHANNEL` | Variable | — | Bot Token 사용 시 채널 ID (예: `C0123456789`) |
| `SLACK_ALERT_WEBHOOK_URL` | Secret | 위와 동일 | 장애/복구 알림을 받을 별도 채널 |
| `GSES_BOARDS` | Variable | 전체 | `notice,seminars,admissions,news,gsai,snuai,snuai_contract` 중 선택 (`all` = 전체). 새로 추가한 게시판은 첫 실행에 알림 없이 기준점만 기록 |
| `GSES_HIGHLIGHT_KEYWORDS` | Variable | — | 쉼표 구분. 포함되면 🔥 강조 + 멘션 (예: `장학,등록금,마감`) |
| `GSES_MENTION` | Variable | — | 강조 글에 붙일 멘션: `here`, `channel`, `U…`(사용자), `S…`(사용자 그룹) |
| `GSES_INCLUDE_KEYWORDS` | Variable | — | 지정 시 이 키워드가 들어간 글만 알림 |
| `GSES_EXCLUDE_KEYWORDS` | Variable | — | 이 키워드가 들어간 글은 알림 제외 (예: `셔틀버스`) |
| `GSES_NOTIFY_TITLE_CHANGES` | Variable | `true` | 제목 변경 알림 |
| `GSES_MAX_POSTS_PER_RUN` | Variable | `20` | 게시판별 1회 최대 알림 수 (초과분은 요약) |
| `GSES_REMINDER_DAYS` | Variable | `1` | 마감 며칠 전에 알릴지. `3,1,0` = D-3·D-1·당일, `off` = 끄기 |
| `GSES_REMINDER_HOUR` | Variable | `8` | 리마인더를 보내기 시작할 시각 (KST). 실행 간격이 몇 시간씩 벌어지므로 이른 시각이 유리합니다 |
| `GSES_DIGEST_WEEKDAY` | Variable | `mon` | 주간 브리핑 요일 (`mon`~`sun`, `off` = 자동 브리핑 끄기) |
| `GSES_DIGEST_HOUR` | Variable | `8` | 주간 브리핑을 보내기 시작할 시각 (KST) |
| `GSES_DEADLINE_RECHECK_HOURS` | Variable | `24` | 마감·행사가 남은 글을 몇 시간마다 다시 읽을지 (`0` = 끄기). 이틀 안으로 다가오면 3시간마다 |
| `GSES_DEADLINE_RECHECK_MAX` | Variable | `8` | 실행당 다시 읽는 글 수 상한 (임박한 순) |
| `GSES_EVENTS` | Variable | `true` | 세미나·행사 일시·장소 추출 (카드 줄, 행사 리마인더, 브리핑, `events.ics`) |
| `GSES_EVENT_REMINDER_DAYS` | Variable | `1` | 행사 며칠 전 아침에 알릴지 (`1,0` = 전날+당일, `off` = 끄기) |
| `GSES_DOCUMENTS` | Variable | `true` | 본문에 날짜가 없으면 첨부 문서(HWP·HWPX·PDF)에서 일정을 읽음 |
| `GSES_EXPORTS` | Variable | `true` | 마감 캘린더(.ics)·새 글 피드(.xml) 공개 |
| `SLACK_WEBHOOK_URL_<게시판>` | Secret | — | 게시판별 채널: `…_NOTICE`, `…_SEMINARS`, `…_ADMISSIONS`, `…_NEWS`, `…_GSAI`, `…_SNUAI`, `…_SNUAI_CONTRACT` |
| `SLACK_WEBHOOK_URL_<사이트>` | Secret | — | 사이트 전체를 한 채널로: `…_GSES`, `…_GSAI`, `…_SNUAI` (게시판별 설정이 우선). 한 채널이 막혀도 다른 채널은 계속 전송 |
| `ANTHROPIC_API_KEY` | Secret | — | 설정하면 AI 2줄 요약 사용 ([자세히](docs/HOW_IT_WORKS.md#ai-요약-선택)) |
| `GSES_AI_MODEL` | Variable | `claude-opus-5-5` | 요약에 쓸 Claude 모델 |
| `GSES_AI_SUMMARY` | Variable | `true` | 키가 있어도 요약을 끄려면 `false` |
| `GSES_HEARTBEAT_URL` | Secret | — | 생존 신호 URL ([자세히](docs/OPERATIONS.md#생존-신호-dead-mans-switch)) |
| `GSES_FAILURE_ALERT_THRESHOLD` | Variable | `3` | 연속 실패 몇 회에 장애 알림을 보낼지 |

키워드는 대소문자를 무시하고 **분류 + 제목**에서 찾습니다. 필터에 걸린 글도 '본 글'로 기록되어 다시 판정하지 않습니다.
로컬 전용 고급 설정(`GSES_MAX_PAGES`, `GSES_REQUEST_DELAY`, `GSES_FETCH_DETAILS`, `GSES_SHOW_IMAGES`, `GSES_STATE_FILE` 등)은 [`env.example`](env.example) 을 참고하세요.

## 수동 실행 (Actions → Run workflow)

| mode | 동작 |
|---|---|
| `run` | 정기 실행과 동일 (새 글 + 마감 리마인더) |
| `dry-run` | 무엇을 보낼지 Job Summary 로만 확인 (전송·저장 없음) |
| `ping` | Slack 연결 테스트 + 감시 중인 게시판/필터/추적 글 수 표시 |
| `test-post` | `board`(+`bbsidx`)의 글 1건을 실제 카드 모양으로 전송 (state 변경 없음) |
| `digest` | 새 글 확인 + 주간 브리핑을 지금 보내기 (같은 주 자동 브리핑과 겹쳐도 한 번만) |
| `init` | 알림 없이 현재 글을 모두 '본 글'로 기록 (기준점 재설정) |
| `status` | 상태 점검: 다가오는 마감·행사, 다음 브리핑, 장애 상태 (실행 Summary 에 표) |

매 실행 결과는 워크플로 실행 화면의 **Summary** 에 표로 정리됩니다.

## 주의사항

- 학교 서버에 부담을 주지 않도록 요청 사이에 0.5초 간격을 두고, 평소에는 게시판당 1번(실행당 7번)만 목록을 요청합니다.
- 사이트 HTML 구조가 바뀌면 파서 수정이 필요합니다. 이 경우 봇이 장애 알림으로 알려 줍니다.

## 라이선스

[MIT](LICENSE)
