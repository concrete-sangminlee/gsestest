# GSES Notice Bot

[![CI](https://github.com/concrete-sangminlee/gsestest/actions/workflows/ci.yml/badge.svg)](https://github.com/concrete-sangminlee/gsestest/actions/workflows/ci.yml)
[![Notice Bot](https://github.com/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml/badge.svg)](https://github.com/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml)

**서울대학교 환경대학원**([gses.snu.ac.kr](https://gses.snu.ac.kr)) 게시판에 새 글이 올라오면 Slack 으로 알려 주는 봇입니다.
GitHub Actions 에서 30분마다 실행되며, 서버 없이 무료로 운영됩니다.

## 주요 기능

| | |
|---|---|
| 📋 **4개 게시판 감시** | 공지사항 · 세미나 및 강연 · 입학안내 · 새소식 (선택 가능) |
| 🔎 **놓치지 않는 감지** | 상단 고정글 포함, 새 글이 많으면 다음 페이지까지 스캔. ID 순서가 아닌 '본 적 있는 글' 집합으로 판정 |
| 🧾 **풍부한 카드** | 잘리지 않은 전체 제목, 분류, 등록일, 조회수, 본문 미리보기, 첨부파일 목록, 이미지 공지 썸네일 |
| ✏️ **제목 변경 알림** | `…안내` → `…안내(연장)` 처럼 마감 연장·일정 변경을 따로 알림 |
| ⏰ **마감 추출 + D-day 리마인더** | 본문의 `11. 27.(금) 17:00까지` 같은 마감을 찾아 카드에 `D-22` 표시, 전날 아침에 `내일 마감` 알림 |
| 🕒 **세미나·행사 일시·장소** | `일시: 2026년 11월 16일(월) 오전 10:00~12:50` · `장소: 82동 113호` 를 읽어 카드에 `🕒 11.16 (월) 10:00~12:50 · 📍 82동 113호`, 전날 아침 `내일 행사` 알림, 취소·시간 변경 알림, 행사 캘린더 |
| 📅 **마감 변경 감지** | 제목은 그대로 두고 본문만 `★ 제출일 … 로 변경` 하는 경우도 하루 한 번 다시 읽어 `11.27 → 12.01` 알림, 리마인더도 새 날짜로 |
| 📆 **캘린더 구독 · RSS** | 모든 마감을 `.ics` 캘린더로, 새 글을 Atom 피드로 공개 → Google/Apple 캘린더·RSS 리더에서 구독. 카드마다 `📅 캘린더` 추가 링크 |
| 🗓 **주간 브리핑** | 매주 월요일 아침: 이번 주 행사 + 마감 일정 + 지난 7일 새 글 |
| 🤖 **AI 2줄 요약** (선택) | `ANTHROPIC_API_KEY` 가 있으면 Claude 가 요약·대상·할 일을 뽑아 카드에 표시 |
| 🔥 **키워드 강조/필터** | 장학·등록금 등은 강조 + `@here` 멘션, 셔틀버스 등은 제외 |
| 🔀 **게시판별 채널** | 세미나는 #seminars 로 처럼 게시판마다 다른 채널로 보내기 |
| 🛡️ **알림 폭탄 방지** | 최초 실행·state 유실·게시판 추가 시 알림 없이 기준점만 기록, 1회 상한 초과분은 '외 N건' 요약 |
| ♻️ **정확히 한 번** | 메시지 단위로 전송 성공 직후 기록 → 중간 실패 시에도 중복 없이 다음 실행에서 이어서 전송 |
| 🚨 **장애 감시** | 연속 수집 실패 시 Slack 장애 알림 1회, 복구되면 복구 알림 |
| 🗄️ **만료 없는 상태 저장** | `bot-state` 브랜치에 커밋 (Artifact 90일·Cache 7일 만료 문제 해결), 이력 추적 가능 |
| 🔋 **자동 중지 방지** | 매 실행·배포마다 워크플로 재활성화 API 호출 → 60일 비활성 중지 방지 + 스케줄 재등록 |
| 🔁 **대기 타이머 릴레이** (권장) | 실행이 끝나면 Environment 대기 타이머(25분)만큼 러너 없이 기다렸다가 다음 실행 → 외부 서비스·토큰 없이 약 27분 간격 ([설정 1분](#대기-타이머-릴레이-권장-1분-설정)) |
| ⏱ **외부 cron** (대안) | cron-job.org 등이 30분마다 GitHub API 로 봇을 실행 ([설정](#외부-cron-으로-실행-대안)) |
| 🐕 **Watchdog** | 별도 워크플로가 매시간 봇의 마지막 실행을 확인, 60분 넘게 비었으면 직접 실행 + 최근 24시간 트리거별 실행 수 표시 |
| 💓 **생존 신호** (선택) | healthchecks.io 등에 매 실행 신호 → 봇이 멈추면 외부 서비스가 메일로 알려 줌 |

## ⚠️ 2026-11 현황과 업그레이드 후 할 일

v1 봇은 **2026-05-08 이후 약 6개월간 멈춰 있었습니다.**

- **원인**: 공개 저장소는 60일간 활동(커밋 등)이 없으면 GitHub 가 스케줄 워크플로를 `disabled_inactivity` 로 자동 중지합니다.
  마지막 커밋(2026-03-09) + 60일 = 2026-05-08 에 정확히 중지되었습니다. 기존 `keepalive.yml` 은 *자기 자신만* 살려 두는 방식이라
  알림 워크플로를 지키지 못했고, 2026-06-01 실행 실패 후 함께 중지되었습니다.
- **v1 의 잠재 버그**: `--init` 이 최신 글 1개만 기준점으로 저장 → 다음 실행에서 화면의 나머지 19개 글이 '새 글'로 한꺼번에 전송될 수 있었습니다.
  Artifact 에 저장되던 state 도 90일 보관 기한이 지나 이미 사라졌습니다.

- **v2 머지 후(2026-11-04)에도** 워크플로는 `active` 로 표시됐지만 스케줄이 하루 넘게 한 번도 돌지 않았습니다.
  비활성 중지에서 풀린 워크플로의 스케줄이 다시 등록되지 않는 GitHub 동작으로 보입니다.
  → v2.1 부터는 **봇 코드가 main 에 반영되면 즉시 한 번 실행**되고, 그 실행이 enable API 를 호출해 스케줄을 다시 등록합니다.

- **v2.2 이후 실측 (11/05~11/09)**: 봇은 정상 동작했지만(19회 모두 성공, 놓친 글 없음) GitHub 예약 실행은
  하루 48번 예정 중 **약 5번(≈10%)만** 실행돼 간격이 4~8시간까지 벌어졌습니다. 부하가 높으면 GitHub 가 예약 실행을
  버리는 공식 동작이라 저장소 쪽에서 고칠 수 없고, 월요일 한 번뿐인 주간 브리핑 슬롯도 버려졌습니다(11/09).
  → v2.3: 주간 브리핑은 그 주 아무 실행에서나 보내도록 바꾸고, **[외부 cron](#외부-cron-으로-실행-대안)** 설정을 추가했습니다.

- **v2.3 이후 실측 (11/13~11/25)**: 실행 84회 모두 성공(GitHub 스케줄 45, Watchdog 39), 실행 간격 중앙값 3.8시간·최대 8시간.
  Watchdog 이 실행의 절반 가까이를 채우고 있습니다. 외부 cron 은 아직 설정되지 않았습니다.

- **v2.5 이후 실측 (11/26~12/02)**: 실행 34회 모두 성공했지만 하루 5.8회, **최대 17.8시간 공백**(봇·Watchdog 모두 멈춤).
  → v2.6: 외부 서비스 없이 저장소 설정 1분으로 약 27분 간격을 만드는 [대기 타이머 릴레이](#대기-타이머-릴레이-권장-1분-설정).
  → v2.3.2: 실행 간격을 감안해 리마인더 시각을 08시로 앞당기고(09시 기준이면 08:46 실행이 대기해 15:32 에야 감),
  수동 브리핑 이중 발송·새 글 카드와 리마인더 중복을 없앴습니다. v2.4: 세미나·행사 일시·장소를 읽습니다.

**업그레이드 후 확인:**

1. 머지되면 Actions 탭에 `push` 로 시작된 실행이 바로 생깁니다 → 초록색이면 `bot-state` 브랜치가 생기고 기준점이 잡힌 것입니다.
   - 기준점 단계에서는 새 글 알림을 보내지 않지만, 최근 글의 **마감 정보는 읽어 두므로** 임박한 마감이 있으면 리마인더는 갑니다.
2. **Run workflow** → `mode: ping` 으로 Slack 연결 확인 (게시판별 채널을 설정했다면 각 채널로 전송)
3. 이후 30분마다 정기 실행됩니다. 봇의 스케줄이 또 멈추더라도 `Bot Watchdog` 워크플로가 매시간 확인해 직접 실행시킵니다.
   둘 다 멈춘 것 같으면 Actions 화면의 **⋯ → Disable workflow → Enable workflow** 를 한 번 해 주세요.

> 별도의 `Keepalive Workflow` 는 v2 에서 삭제되었습니다 (알림 워크플로가 스스로 타이머를 초기화). Actions 목록에 남아 있다면 무시하셔도 됩니다.

## 동작 방식

```
 ┌──────────── GitHub Actions (30분마다, 동시 실행 금지) ─────────────┐
 │                                                                   │
 │  bot-state 브랜치 ──restore──▶ state.json                          │
 │                                   │                               │
 │  gses.snu.ac.kr ──목록 스캔──▶ 새 글 / 제목 변경 판정 ──▶ 필터·강조  │
 │        ▲                          │                    │          │
 │        └─── 상세 페이지 ◀──────────┘                    ▼          │
 │                                              Slack (게시판별 카드)  │
 │                                                        │          │
 │  bot-state 브랜치 ◀──save (변경 시에만 커밋)── state.json ◀┘          │
 │                                                                   │
 │  keepalive: PUT /actions/workflows/…/enable (60일 타이머 초기화)     │
 └───────────────────────────────────────────────────────────────────┘
```

- **판정 기준**: 게시글 ID(`bbsidx`)는 게시판 전체에서 공유되는 전역 번호지만 **등록 순서와 일치하지 않습니다**
  (예: 6220 이 6263 보다 늦게 게시). 그래서 '가장 큰 ID 이후'가 아니라 '본 적 없는 ID' 로 판정합니다.
- **스캔 범위**: 1페이지의 일반 글이 모두 이미 본 글이면 거기서 멈춥니다. 평소에는 게시판당 요청 1번(총 4번)이면 끝납니다.
- **기준점**: state 가 없거나, 새 게시판이 추가되거나, v1 state 에서 넘어오면 해당 게시판은 알림 없이 현재 글(최대 3페이지)을 기록만 합니다.

## 빠른 시작 (GitHub Actions)

1. **Slack Incoming Webhook 발급**: Slack App 생성 → Incoming Webhooks 활성화 → 채널 선택 → URL 복사
2. **Secret 등록**: 저장소 **Settings → Secrets and variables → Actions → New repository secret**
   - `SLACK_WEBHOOK_URL` = 발급받은 URL
3. **(선택) Variables 등록**: 같은 화면의 **Variables** 탭에서 아래 설정값을 추가
4. **Actions** 탭에서 워크플로를 켜고 `mode: ping` 으로 테스트

> Webhook URL 은 절대 코드/README 에 커밋하지 마세요.

## 대기 타이머 릴레이 (권장, 1분 설정)

GitHub 예약 실행은 부하가 높으면 버려집니다. 이 저장소 실측: **11/26~12/02 하루 5.8회, 최대 17.8시간 공백**
(12/01 12:04 ~ 12/02 05:57 KST 동안 봇도 Watchdog 도 한 번도 실행되지 않음). 이 상태면 전날 아침 리마인더와
새 글 알림이 반나절씩 늦습니다.

릴레이는 실행이 끝날 때 `bot-chain` 환경의 **대기 타이머**만큼 기다렸다가 다음 실행을 요청합니다.
기다리는 동안은 러너를 쓰지 않고 과금 시간에도 들어가지 않습니다 (GitHub 문서: *Wait time will not count towards your
billable time*). 외부 서비스·토큰이 필요 없고, 저장소 관리자가 **한 번만** 아래를 해 두면 됩니다.

1. 저장소 **Settings → Environments → New environment** → 이름 `bot-chain` → *Configure environment*
2. **Wait timer** 체크 → `25` (분) → **Save protection rules**
3. 끝. 다음 실행부터 자동으로 이어집니다 (바로 시작하려면 *Actions → GSES 공지사항 확인 및 Slack 알림 → Run workflow*).

- 실행 목록에 `GSES 봇 · run · chain` 이 약 27분 간격으로 쌓이면 동작 중입니다. 실행마다 `bot-chain` 환경에
  배포 기록(deployment)이 하나씩 남습니다 (저장소 첫 화면의 *Deployments* — 무시해도 됩니다).
- **끄기**: 환경의 Wait timer 를 해제하거나 환경을 삭제. 다음 차례부터 릴레이가 멈추고 예약 실행·Watchdog 만 남습니다.
- **안전장치**: 환경이 없거나 타이머가 10분 미만이면 릴레이 작업 자체를 건너뜁니다(없는 환경을 참조하면 GitHub 가 보호 규칙
  없이 자동 생성하므로 먼저 확인). 타이머가 실제로 적용되지 않은 채 실행되면(실행 후 경과 시간으로 확인) 다음 요청을 멈추고,
  더 최근에 시작된 정기 실행이 있으면 그쪽에 넘겨 릴레이가 항상 하나만 돌게 합니다.
- 릴레이가 어떤 이유로 끊겨도 GitHub 예약 실행이나 Watchdog 이 실행되는 순간 다시 이어집니다.

## 외부 cron 으로 실행 (대안)

GitHub 예약 실행은 부하가 높으면 버려집니다(이 저장소 실측 약 10%만 실행). 무료 외부 cron 서비스가 30분마다
GitHub API 로 봇을 실행하게 하면 정시에 돕니다. 한 번만 설정하면 되고 5분 정도 걸립니다.
GitHub 예약 실행과 Watchdog 은 그대로 두어 외부 cron 이 멈춰도 보조로 동작합니다 (봇 작업은 한 번에 하나만 돌고, 기다리던 실행은 더 새로운 실행이 오면 취소됩니다).

### 1) GitHub 토큰 만들기 (2분)

1. <https://github.com/settings/personal-access-tokens/new> (Fine-grained token)
2. **Token name**: `gses-notice-bot-cron` · **Expiration**: 1년 (만료 전에 같은 방법으로 새로 만들어 교체)
3. **Repository access** → *Only select repositories* → `concrete-sangminlee/gsestest`
4. **Permissions** → *Repository permissions* → **Actions** → `Read and write` (Metadata 는 자동으로 Read-only)
5. **Generate token** → `github_pat_…` 복사 (이 화면을 닫으면 다시 볼 수 없습니다)

이 토큰으로 할 수 있는 일은 **이 저장소의 워크플로 실행·취소·로그 관리뿐**입니다 (코드·Secret 접근 불가).
노출됐다면 같은 화면에서 바로 *Revoke* 하세요. 만들고 나서 아래처럼 확인할 수 있습니다 (선택).

```bash
GSES_DISPATCH_TOKEN=github_pat_여기에_붙여넣기 scripts/trigger_bot.sh
```

`✅ … 실행을 요청했습니다 (HTTP 204)` 가 나오고 Actions 탭에 `workflow_dispatch` 실행이 생기면 성공입니다.

### 2) cron-job.org 에 등록 (3분)

<https://console.cron-job.org/signup> 에서 무료 가입 → **CREATE CRONJOB**

| 항목 | 값 |
|---|---|
| Title | `GSES Notice Bot` |
| URL | `https://api.github.com/repos/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml/dispatches` |
| Execution schedule | *Every 30 minutes* |
| ADVANCED → Request method | `POST` |
| ADVANCED → Headers | 아래 4개 (Key / Value) |
| ADVANCED → Request body | `{"ref":"main","inputs":{"mode":"run","via":"cron"}}` |
| Notifications (선택) | *Notify me when execution fails* 켜기 → 토큰 만료 시 메일로 알 수 있음 |

| Header key | Value |
|---|---|
| `Accept` | `application/vnd.github+json` |
| `Authorization` | `Bearer github_pat_…` (1단계 토큰) |
| `X-GitHub-Api-Version` | `2022-11-28` |
| `Content-Type` | `application/json` |

저장 후 **TEST RUN** → 응답 코드 **204** 면 끝입니다. (401 = 토큰 오류·만료, 403 = Actions 권한 없음, 404 = 저장소 선택 누락)

### 3) 동작 확인

- Actions 탭: 30분마다 `workflow_dispatch` 실행이 생깁니다 (실행자 = 토큰 주인).
- `Bot Watchdog` 실행의 Summary: `최근 24시간 봇 실행: 대기 타이머 릴레이 50 · GitHub 스케줄 5 · Watchdog 1 …` 처럼 트리거별 횟수가 나옵니다.
- 직접 운영하는 서버가 있다면 cron-job.org 대신 crontab 에 `*/30 * * * * GSES_DISPATCH_TOKEN=… /path/to/scripts/trigger_bot.sh` 도 됩니다.

> 공개 저장소의 GitHub Actions 실행 시간은 무료입니다. 30분마다 1분 이내로 끝나며, 학교 사이트에는 실행당 4번만 요청합니다.

## 설정

Secrets 는 **Secrets** 탭, 나머지는 **Variables** 탭에 등록합니다. 로컬에서는 `.env` 를 씁니다 (`cp env.example .env`).

| 이름 | 위치 | 기본값 | 설명 |
|---|---|---|---|
| `SLACK_WEBHOOK_URL` | Secret | — | **필수**(또는 Bot Token). Incoming Webhook URL |
| `SLACK_BOT_TOKEN` | Secret | — | Webhook 대신 `chat.postMessage` 사용 (`chat:write`, 봇을 채널에 초대) |
| `SLACK_CHANNEL` | Variable | — | Bot Token 사용 시 채널 ID (예: `C0123456789`) |
| `SLACK_ALERT_WEBHOOK_URL` | Secret | 위와 동일 | 장애/복구 알림을 받을 별도 채널 |
| `GSES_BOARDS` | Variable | 전체 | `notice,seminars,admissions,news` 중 선택 |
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
| `GSES_DEADLINE_RECHECK_HOURS` | Variable | `24` | 마감·행사가 남은 글을 몇 시간마다 다시 읽을지 (`0` = 끄기) |
| `GSES_DEADLINE_RECHECK_MAX` | Variable | `8` | 실행당 다시 읽는 글 수 상한 (임박한 순) |
| `GSES_EVENTS` | Variable | `true` | 세미나·행사 일시·장소 추출 (카드 줄, 행사 리마인더, 브리핑, `events.ics`) |
| `GSES_EVENT_REMINDER_DAYS` | Variable | `1` | 행사 며칠 전 아침에 알릴지 (`1,0` = 전날+당일, `off` = 끄기) |
| `GSES_EXPORTS` | Variable | `true` | 마감 캘린더(.ics)·새 글 피드(.xml) 공개 |
| `SLACK_WEBHOOK_URL_<게시판>` | Secret | — | 게시판별 채널: `…_NOTICE`, `…_SEMINARS`, `…_ADMISSIONS`, `…_NEWS` |
| `ANTHROPIC_API_KEY` | Secret | — | 설정하면 AI 2줄 요약 사용 ([아래](#ai-요약-선택) 참고) |
| `GSES_AI_MODEL` | Variable | `claude-opus-5-5` | 요약에 쓸 Claude 모델 |
| `GSES_AI_SUMMARY` | Variable | `true` | 키가 있어도 요약을 끄려면 `false` |
| `GSES_HEARTBEAT_URL` | Secret | — | 생존 신호 URL ([아래](#생존-신호-dead-mans-switch) 참고) |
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

## 마감 리마인더

새 글(과 기준점 단계의 최근·고정 글)의 본문에서 마감을 찾아 `state.json` 에 기록하고, 정해진 날 아침에 알립니다.

```
⏰  내일 마감 · 2건
┃ 내일 마감 · 11.27 (금) 17:00 — 논문 프로포절 신청서 제출
┃ 📢 [환경관리학과] 2026-2 환경관리학과 석사논문 프로포절 공고 …               [열기]
┃ ───────────────────────────────────────────
┃ 내일 마감 · 11.27 (금) — 수강료 및 납부기간 · 2차(최종)
┃ 📢 2026학년도 동계 계절수업 수강료 납부 및 환불 계획 안내                      [열기]
```

- **마감으로 보는 것**: 날짜 바로 뒤 `까지`/`마감`, 기간(`A ~ B`)의 끝, 같은 줄의 `제출·신청·접수·납부·모집·Deadline`.
  표 형식 공지는 소제목(`가. 수강료 및 납부기간`)과 행 이름(`1차`)으로 라벨을 붙입니다.
- **제외하는 것**: `일시`, `발표일`, `통제 일시`, `운영기간`, `설명회` 같은 행사 날짜, 지난 날짜.
  제목이 통제·운행·공사·점검 안내인 글은 그 줄에 `신청·제출·접수` 같은 말이 있을 때만 마감으로 봅니다.
  축제·학술대회 같은 행사 글의 `기간: A ~ B`, 환불 일정표(`환불기간 및 환불액`)도 마감이 아닙니다.
- **요일 검증**: 실제 공지의 `2026. 1. 4.(월)` 은 2027년의 오타(2026-01-04 는 일요일)여서 요일로 연도를 바로잡고,
  `November 16 (Fri)` 처럼 어느 해와도 요일이 맞지 않는 날짜는 버립니다.
- **한 번씩만**: 마감·단계(D-3, D-1…)마다 한 번만 보냅니다. 봇이 멈췄다 돌아오면 가장 가까운 단계 하나만 보냅니다.
- **새 글과 겹치지 않게**: 리마인더 시각이 지난 뒤에 올라온 글은 새 글 카드의 `🚨 내일 마감` 이 리마인더를 대신합니다.
- 제목이 `…(연장)` 처럼 바뀌면 상세를 다시 읽어 마감도 새 날짜로 갱신합니다. 키워드 필터도 그대로 적용됩니다.

## 세미나·행사 일시·장소

세미나 게시판 글(과 제목이 세미나·특강·설명회·콜로키움·워크숍 등인 공지)에서 일시와 장소를 읽습니다.
2026-11 실측: 세미나 글 60건 모두 본문에 `일시:` 줄이 있었고, 사람이 적은 정답 74건과 시작 일시가 전부 일치했습니다
(포스터 이미지에만 일시가 있는 입학설명회 3건은 읽지 못합니다).

```
┃ [환경대학원 제260차 콜로키움] 사라지는 마을, 어떻게 도시를 지킬까?            [열기]
┃ `세미나` · 🗓 2026.11.10 · 📎 1
┃ 🕒 11.16 (월) 10:00~12:50  ·  📍 82동 113호  ·  💻 온라인  ·  📅 캘린더
```

- **읽는 표기**: `일시`·`일 시`·`시간`·`일시 및(·) 장소`·`Date & Time`, `오전 10:00~12:50`, `오후 2:00 - 5:00`, `16~18시`,
  `오후 2시 ~ 4시 30분`, 괄호 없는 요일(`2026. 05. 08. 금.`), `'26.12.2.(수)`, 여러 회차(`나. 일 시` 아래 `- 제6회: …`),
  며칠짜리 행사(`기간: A ~ B`), Zoom/Meet 주소, 취소 표시(제목의 `취소`, 본문 맨 위 `── 취 소 ──`).
- **읽지 않는 것**: `통제 일시`·`작업 일시`처럼 행사가 아닌 일시, 행사 글이 아닌 공지의 `일시:`.
- **마감과 겹치지 않음**: 행사 일시로 쓴 줄은 마감 추출에서 빠집니다.
- **행사 리마인더**: 전날 아침(`GSES_REMINDER_HOUR`, 기본 08시) `🕒 내일 행사`. 시작한 뒤에는 보내지 않고, 취소된 행사는 빼고,
  리마인더 시각 이후 올라온 글은 새 글 카드가 대신합니다.
- **변경·취소 알림**: 행사가 남은 글은 하루 한 번 다시 읽어 취소되거나 시각·장소가 바뀌면 `🕒 행사 일정 변경` (회차가 하나인 글만).
- **행사 캘린더**: `events.ics` (마감 캘린더와 별도라 원하는 것만 구독). 취소되면 `STATUS:CANCELLED`.
- v2.4 이전에 기록된 최근 30일 행사 글은 업그레이드 후 몇 번의 실행에 걸쳐 알림 없이 일시를 보충합니다.

## 마감 변경 감지

실제 공지는 제목은 그대로 두고 본문 맨 위에 `★ 프로포절 신청서 제출일 11. 27.(금) 17:00 로 변경` 처럼 고치는 경우가 많습니다.
마감·행사가 남은 글은 하루 한 번(실행당 최대 8건, 임박한 순 — `GSES_DEADLINE_RECHECK_MAX`) 상세를 다시 읽어 비교합니다.

```
📅  마감 일정 변경 · 1건
┃ 논문 프로포절 신청서 제출 · ~11.27 (금) 17:00~ → 12.01 (화) 17:00 · `D-26` · 📅 캘린더
┃ 📢 [환경관리학과] 2026-2 환경관리학과 석사논문 프로포절 공고 …                  [열기]
```

- 같은 라벨의 날짜가 바뀌면 '변경', 새 라벨이면 '추가'. 사라지기만 한 마감은 알리지 않습니다.
- 리마인더는 새 날짜를 따라갑니다 (옛 날짜로는 보내지 않음).
- 봇의 추출 규칙이 개선돼 결과가 달라진 경우는 알림 없이 조용히 갱신합니다 (state 의 `rules` 버전).

## 캘린더 구독 · RSS

매 실행 후 `bot-state` 브랜치에 두 파일이 함께 커밋됩니다 (내용이 바뀔 때만).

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

## 주간 브리핑

매주 월요일 08:00 (KST) 이후 첫 실행에서 앞으로 7일 안의 마감과 지난 7일 새 글을 한 메시지로 보냅니다.
특정 예약 시각 하나에 기대지 않아서 GitHub 가 예약 실행을 버려도 그 주 안에 갑니다 (기준 시각에서 2일이 지나면 다음 주로).
수동 실행(`mode: digest`)은 언제든 보냅니다(같은 실행에서 한 번만 보내므로 자동 브리핑과 겹치지 않음). 새 글이 없는 주에도 오므로 '봇이 살아 있다'는 신호도 됩니다.

## AI 요약 (선택)

[Anthropic Console](https://console.anthropic.com) 에서 API 키를 만들어 Secret `ANTHROPIC_API_KEY` 로 등록하면,
새 글 카드의 본문 미리보기 자리에 Claude 가 만든 요약이 들어갑니다.

```
🤖 2026-2학기 환경관리학과 석사논문 프로포절 일정 안내로, 신청서 제출 기한이 11/27(금) 17:00로 변경됨.
👥 환경관리학과 석사과정 · ✅ 11/27 17:00까지 프로포절 신청서를 이메일 또는 학과사무실에 제출
```

- 모델: 기본 `claude-opus-5-5`, 요약 작업이라 `effort: low` 로 호출합니다. `GSES_AI_MODEL` 로 바꿀 수 있습니다.
- 비용: 글 1건에 대략 $0.02–0.04 (입력 수천 토큰 + 짧은 출력). 하루 새 글 5건이면 한 달 $3–6 수준입니다.
  한 번 실행에 최대 10건까지만 요약합니다 (`GSES_AI_MAX_POSTS_PER_RUN`).
- 구조화 출력(JSON 스키마)으로 받고, 안전 분류기가 거절하면 서버 측 fallback(`fallbacks: "default"`)이 다른 모델로 자동 재시도합니다.
- 키가 틀리거나 API 장애가 나도 알림은 그대로 갑니다 (요약 대신 원문 미리보기). 마감 추출·리마인더는 AI 없이 동작합니다.
- 공지 본문은 Anthropic API 로 전송됩니다. 공개 게시판 내용이지만, 원치 않으면 키를 등록하지 마세요.

## 생존 신호 (dead man's switch)

v1 처럼 GitHub 스케줄이 조용히 멈추면 봇 스스로는 알릴 방법이 없습니다. 외부 감시 서비스를 붙이면 신호가 끊겼을 때 메일을 받을 수 있습니다.

1. [healthchecks.io](https://healthchecks.io) (무료) 에서 Check 를 만들고 Period `30 minutes`, Grace `2 hours` 정도로 설정
2. Ping URL(`https://hc-ping.com/…`)을 Secret `GSES_HEARTBEAT_URL` 로 등록

매 실행이 끝나면 성공 시 그 URL, 실패 시 `…/fail` 을 호출합니다. healthchecks.io 외에 GET 핑을 받는 서비스(Better Stack, Uptime Kuma push 등)도 쓸 수 있습니다.

## 로컬 실행

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
cp env.example .env
```

```bash
python -m gses_bot --help
```

| 명령 | 설명 |
|---|---|
| `python -m gses_bot` | 새 글 확인 후 전송 (`run`) |
| `python -m gses_bot --dry-run` | 전송/저장 없이 확인 |
| `python -m gses_bot --dry-run --json` | 보낼 Slack 메시지 JSON 출력 |
| `python -m gses_bot init` | 기준점만 저장 |
| `python -m gses_bot ping` | Slack 연결 테스트 |
| `python -m gses_bot test-post --board seminars` | 최신 글 1건 테스트 전송 |
| `python -m gses_bot preview --bbsidx 6298` | 메시지 JSON + [Block Kit Builder](https://app.slack.com/block-kit-builder) 미리보기 링크 |
| `python -m gses_bot digest --dry-run` | 주간 브리핑 미리보기 (JSON) |
| `python -m gses_bot status` | state 요약 (추적 글 수, 다가오는 마감 수 등) |

v1 명령(`python fetch_announcements.py --init/--dry-run/--ping/--send-on-first-run`, `TEST_MODE=true`)도 그대로 동작합니다.
cron 으로 돌릴 때는 아래 예처럼 등록하세요 (경로는 환경에 맞게 수정).

```bash
7,37 * * * * cd /path/to/gsestest && .venv/bin/python -m gses_bot >> bot.log 2>&1
```

종료 코드: `0` 정상 · `1` Slack 전송 실패 또는 장애 기준 이상 연속 수집 실패 · `2` 설정 오류 · `3` state 파일 손상

## Slack 메시지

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
┃ ⏰ D-25 · 11.27 (금) 17:00 — 논문 프로포절 신청서 제출  외 3건  · 📅 캘린더
┃ 🤖 2026-2 환경관리학과 석사논문 프로포절 일정 안내 … (AI 요약, 없으면 본문 미리보기)
┃ 📎 [붙임1] (양식) 석사논문 프로포절.zip (92 KB) · [붙임2] … (42 KB) (원문에서 내려받기)
┃ [📋 공지사항 전체 보기]
┃ 🤖 GSES Notice Bot v2.3.0 · 서울대학교 환경대학원 게시판 자동 알림
```

- 첨부파일은 이름과 크기만 표시합니다. 사이트가 다운로드 시 같은 사이트 Referer 를 요구해서, Slack 에서 직접 링크하면 404 가 나기 때문입니다.
- 본문이 거의 없는 이미지 공지(예: 자료실 운영 시간표)는 이미지를 함께 보여 줍니다. Slack 이 이미지를 못 가져오면 자동으로 이미지 없이 다시 보냅니다.

## 상태(state) 관리

`bot-state` 브랜치의 `state.json` 에 저장됩니다. 내용이 바뀐 실행에서만 커밋하므로 이력이 곧 '처리 기록'입니다.

```jsonc
{
  "version": 2,
  "boards": { "notice": { "initialized_at": "2026-11-04T13:30:00+09:00" } },
  "seen": {
    "6298": {
      "board": "notice", "title": "…(목록 제목)", "full_title": "…", "category": "학사 논문",
      "posted": "2026-11-02", "first_seen": "…",
      "deadlines": [{ "at": "2026-11-27T17:00+09:00", "label": "논문 프로포절 신청서 제출", "has_time": true }],
      "rules": 5, "checked_at": "…",
      "reminded": ["2026-11-27T17:00+09:00|1"],
      "event_rules": 1
    },
    "6307": {
      "board": "seminars", "title": "[환경대학원 제260차 콜로키움] …", "posted": "2026-11-10", "first_seen": "…",
      "events": [{ "start": "2026-11-16T10:00+09:00", "end": "2026-11-16T12:50+09:00", "all_day": false, "place": "82동 113호" }],
      "event_rules": 1,
      "event_reminded": ["2026-11-16T10:00+09:00|1"]
    }
  },
  "health": { "consecutive_failures": 0, "alert_sent": false, "last_error": null },
  "digest": { "last_sent_at": "2026-11-09T08:41:00+09:00" }
}
```

- **초기화**: `bot-state` 브랜치를 삭제하거나 `mode: init` 실행 → 다음 실행은 알림 없이 기준점부터 다시 시작
- **되돌리기**: `bot-state` 브랜치에서 이전 커밋으로 되돌리면 그 이후 글이 다시 전송됩니다
- **v1 호환**: 예전 `state.json`(`processed_bbsidx`)은 자동으로 v2 로 변환됩니다 (게시판 기준점은 안전하게 다시 잡음)
- **손상 시**: 조용히 초기화하지 않고 종료 코드 3 으로 실패합니다 (글을 놓치거나 폭탄 알림을 보내지 않도록)

## 트러블슈팅

| 증상 | 확인할 것 |
|---|---|
| 알림이 전혀 안 옴 | Actions 탭에서 워크플로가 **Enabled** 인지, 최근 실행이 있는지 확인 → `mode: ping` |
| 실행 간격이 몇 시간씩 벌어짐 | GitHub 예약 실행이 버려지는 것입니다. [대기 타이머 릴레이](#대기-타이머-릴레이-권장-1분-설정)(1분 설정) 또는 [외부 cron](#외부-cron-으로-실행-대안) |
| 릴레이가 안 이어짐 | 봇 실행의 *릴레이 확인* 단계 로그: `대기 타이머가 없거나` → 환경 설정 확인 / *다음 실행 예약* 작업의 Summary 에 멈춘 이유 |
| 외부 cron 이 401/403 | 401: 토큰 만료·오타 → 새 토큰으로 헤더 교체 / 403: 토큰에 Actions `Read and write` 권한 추가 |
| `active` 인데 정기 실행이 없음 | `Bot Watchdog` 실행 기록(Summary)에 마지막 봇 실행 시각이 나옵니다. 둘 다 멈췄다면 **⋯ → Disable → Enable** 또는 `Run workflow` 한 번 |
| 캘린더에 안 보임 | Google Calendar 는 구독 캘린더를 몇 시간~하루 간격으로 새로 읽습니다. `.ics` 주소를 브라우저로 열어 최신인지 확인 |
| 마감이 이상하게 잡힘 | `python -m gses_bot preview --bbsidx <번호>` 로 카드의 ⏰ 줄 확인. 표기 예시를 이슈로 남겨 주시면 규칙에 추가합니다 |
| 첫 실행인데 아무것도 안 옴 | 정상입니다. 첫 실행은 기준점만 저장합니다. 미리 보려면 `mode: test-post` |
| 🚨 장애 알림 | 실행 로그의 오류 확인. `구조를 찾을 수 없습니다`·`1쪽에 글이 없습니다` 는 사이트 점검·개편 → 계속되면 `gses_bot/scraper.py` 셀렉터 수정 |
| Slack 전송 실패 + `💡` 안내 | 로그의 💡 줄이 할 일입니다. `no_service`/`invalid_token` = 웹훅 삭제 → 새 웹훅으로 `SLACK_WEBHOOK_URL` 교체, `channel_is_archived` = 채널 복원 |
| 지금 상태가 궁금함 | **Run workflow** → `mode: status`: 실행 요약(Summary)에 다가오는 마감·행사, 다음 브리핑, 장애 상태가 표로 나옵니다 |
| 세미나 일시가 안 보임 | 일시가 포스터 이미지에만 있는 글은 읽지 못합니다. 본문 표기 예시를 이슈로 남겨 주세요 (`preview --bbsidx <번호>`) |
| 같은 글이 두 번 옴 | `bot-state` 브랜치의 최근 커밋, 워크플로 동시 실행 여부 확인 (봇 작업은 concurrency 로 한 번에 하나만 실행) |
| `invalid_blocks` | 카드 구성 문제. `python -m gses_bot preview --bbsidx <번호>` 로 JSON 을 Block Kit Builder 에서 확인 |
| 워크플로가 또 꺼짐 | keepalive 단계 로그 확인 (`actions: write` 권한 필요). 다시 Enable 하면 됩니다 |

## 개발

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

```bash
ruff check . && ruff format --check .
```

테스트는 실제 사이트에서 떠 온 HTML 픽스처(`tests/fixtures/`, 연락처 마스킹)로 파서·상태·전송·장애 시나리오를 검증합니다.
CI 는 Python 3.10–3.13 에서 테스트, Ruff, ShellCheck 를 실행합니다.

```
.
├── gses_bot/
│   ├── cli.py          # 명령행 (run/init/ping/test-post/preview/digest/status), 생존 신호
│   ├── bot.py          # 오케스트레이션: 스캔 → 판정 → 필터 → 전송 → 리마인더 → 저장 → 장애 감시
│   ├── scraper.py      # 목록/상세 페이지 파서, 페이지 스캔
│   ├── deadlines.py    # 본문 마감 추출 (한/영 날짜, 기간, 요일 검증, 표 형식)
│   ├── events.py       # 세미나·행사 일시·장소 추출 (회차, 취소, Zoom, 마감과 상호 배제)
│   ├── ai.py           # Claude API 요약 (선택)
│   ├── exports.py      # 마감 캘린더(.ics) · 새 글 피드(Atom)
│   ├── messages.py     # Slack Block Kit 메시지 빌더
│   ├── slack.py        # Webhook/Bot Token 전송, 재시도·rate limit 처리
│   ├── state.py        # state.json v2 (원자적 저장, v1 마이그레이션, 정리)
│   ├── config.py       # 환경변수 설정
│   ├── boards.py       # 게시판 정의
│   └── report.py       # 실행 요약 (콘솔/Job Summary)
├── scripts/state_branch.sh          # bot-state 브랜치 복원/저장 (+ 구독 파일 공개)
├── scripts/watchdog.sh              # 봇이 멈췄으면 직접 실행 + 트리거별 실행 수
├── scripts/trigger_bot.sh           # 외부 cron/토큰 확인용 workflow_dispatch 호출
├── scripts/chain.sh                 # 대기 타이머 릴레이 (check: 켤지 판단, relay: 다음 실행 요청)
├── tests/                           # pytest + 실제 HTML 픽스처
├── fetch_announcements.py           # v1 호환 진입점
└── .github/workflows/
    ├── check_announcements.yml      # 30분마다 + 월요일 브리핑 + 배포 시 즉시 실행
    ├── watchdog.yml                 # 매시간 봇 생존 확인 (스케줄 이중화)
    └── ci.yml                       # 테스트/린트
```

## 주의사항

- 학교 서버에 부담을 주지 않도록 요청 사이에 0.5초 간격을 두고, 평소에는 실행당 4번만 요청합니다.
- 사이트 HTML 구조가 바뀌면 파서 수정이 필요합니다. 이 경우 봇이 장애 알림으로 알려 줍니다.

## 라이선스

MIT
