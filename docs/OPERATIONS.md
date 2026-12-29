# 운영 가이드

봇을 맡은 사람이 알아야 할 것: 실행 간격 확보, 생존 신호, 상태 관리, 문제 해결.
처음 설정은 [README 의 빠른 시작](../README.md#빠른-시작) 을 보세요.

## 실행 간격

GitHub 예약 실행(cron)은 부하가 높으면 버려집니다. 이 저장소 실측: 하루 4~6회, 공백 최대 26시간 (2026-11~12).
이 상태면 새 글 알림과 전날 아침 리마인더가 반나절씩 늦을 수 있습니다.
다음 둘 중 하나로 약 30분 간격을 만들 수 있습니다. 예약 실행과 Watchdog 은 그대로 두어 보조로 동작합니다.

## 대기 타이머 릴레이 (권장, 1분 설정)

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

무료 외부 cron 서비스가 30분마다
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

> 공개 저장소의 GitHub Actions 실행 시간은 무료입니다. 30분마다 1분 이내로 끝나며, 학교 사이트에는 평소 실행당 7번만 목록을 요청합니다.

## 생존 신호 (dead man's switch)

v1 처럼 GitHub 스케줄이 조용히 멈추면 봇 스스로는 알릴 방법이 없습니다. 외부 감시 서비스를 붙이면 신호가 끊겼을 때 메일을 받을 수 있습니다.

1. [healthchecks.io](https://healthchecks.io) (무료) 에서 Check 를 만들고 Period `30 minutes`, Grace `2 hours` 정도로 설정 (릴레이나 외부 cron 으로 30분 간격을 만든 경우. 예약 실행만 쓰면 공백이 하루까지 벌어지므로 Period `6 hours`, Grace `1 day`)
2. Ping URL(`https://hc-ping.com/…`)을 Secret `GSES_HEARTBEAT_URL` 로 등록

매 실행이 끝나면 성공 시 그 URL, 실패 시 `…/fail` 을 호출합니다. healthchecks.io 외에 GET 핑을 받는 서비스(Better Stack, Uptime Kuma push 등)도 쓸 수 있습니다.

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
      "rules": 11, "checked_at": "…",
      "reminded": ["2026-11-27T17:00+09:00|1"],
      "event_rules": 5
    },
    "6307": {
      "board": "seminars", "title": "[환경대학원 제260차 콜로키움] …", "posted": "2026-11-10", "first_seen": "…",
      "events": [{ "start": "2026-11-16T10:00+09:00", "end": "2026-11-16T12:50+09:00", "all_day": false, "place": "82동 113호" }],
      "event_rules": 5,
      "event_reminded": ["2026-11-16T10:00+09:00|1"]
    }
  },
  "health": { "consecutive_failures": 0, "alert_sent": false, "last_error": null },
  "digest": { "last_sent_at": "2026-11-09T08:41:00+09:00" },
  "rules": { "deadlines": 11, "events": 5 }
}
```

글 항목에 잠깐 붙었다 사라지는 표시 (손으로 고칠 일은 없습니다):

| 키 | 뜻 | 사라지는 때 |
|---|---|---|
| `detail_pending` | 카드를 보낼 때 상세를 못 읽음 (값 = 다시 시도한 횟수) | 상세를 읽거나 8번 실패 |
| `change_pending` | 바뀐 마감·행사를 알리려다 Slack 전송 실패 | 다음 실행에서 알린 뒤 |
| `rescan` | 추출 규칙이 바뀌어 새 규칙으로 다시 읽을 글 | 다시 읽거나 3번 실패 |
| `dates_added_at` | 카드를 보낸 뒤에 알게 된 일정 (리마인더를 건너뛰지 않음) | 일정이 정리될 때 |
| `followups` | 날짜가 없던 글을 다시 읽은 횟수 (처음 본 뒤 1·3·7일) | 남겨 둠 |
| `dates_from` | 일정을 읽은 첨부파일 이름 | 본문에서 일정을 찾거나 일정이 없어질 때 |
| `gone_at` | 게시판에서 내려간 글로 확인한 시각 | 글이 목록에 다시 보일 때 |
| `absent_checked` | 목록에는 없지만 열리는 글을 마지막으로 확인한 시각 (하루 한 번만 확인) | 남겨 둠 |
| `dates_lost` | 상세를 3번 못 읽어 일정을 지운 글 (되살아나도 '마감 추가' 로 알리지 않음) | 상세를 읽으면 |
| `detail_failures` · `detail_failed_at` | 일정이 남은 글의 상세 읽기 연속 실패 횟수와 마지막으로 센 시각 (하루에 한 번만 셈) | 읽으면 지움, 3번이면 일정 삭제 |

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
| 🚨 장애 알림 | 실행 로그의 오류 확인. `찾을 수 없습니다`·`해석하지 못했습니다`·`형식(rss > channel)이 아닙니다`·`1쪽에 글이 없습니다` 는 사이트 점검·개편 → 계속되면 `gses_bot/scraper.py` 셀렉터 수정 |
| Slack 전송 실패 + `💡` 안내 | 로그의 💡 줄이 할 일입니다. `no_service`/`invalid_token` = 웹훅 삭제 → 새 웹훅으로 `SLACK_WEBHOOK_URL` 교체, `channel_is_archived` = 채널 복원 |
| 지금 상태가 궁금함 | **Run workflow** → `mode: status`: 실행 요약(Summary)에 다가오는 마감·행사, 다음 브리핑, 장애 상태가 표로 나옵니다 |
| 세미나 일시가 안 보임 | 일시가 포스터 이미지에만 있는 글은 읽지 못합니다. 본문 표기 예시를 이슈로 남겨 주세요 (`preview --bbsidx <번호>`) |
| 같은 글이 두 번 옴 | `bot-state` 브랜치의 최근 커밋, 워크플로 동시 실행 여부 확인 (봇 작업은 concurrency 로 한 번에 하나만 실행) |
| `invalid_blocks` | 카드 구성 문제. `python -m gses_bot preview --bbsidx <번호>` 로 JSON 을 Block Kit Builder 에서 확인 |
| 워크플로가 또 꺼짐 | keepalive 단계 로그 확인 (`actions: write` 권한 필요). 다시 Enable 하면 됩니다 |
