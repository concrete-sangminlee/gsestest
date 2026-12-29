# 개발 가이드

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
| `python -m gses_bot preview --board gsai --bbsidx 18656` | 다른 사이트 글 미리보기 (gsai 글 ID · snuai uid) |
| `python -m gses_bot preview --bbsidx 6298` | 메시지 JSON + [Block Kit Builder](https://app.slack.com/block-kit-builder) 미리보기 링크 |
| `python -m gses_bot digest --dry-run --force` | 주간 브리핑 미리보기 (JSON). `--force` 가 없으면 최근 6일 안에 보낸 경우 건너뜀 |
| `python -m gses_bot status` | state 요약 (추적 글 수, 다가오는 마감 수 등) |

v1 명령(`python fetch_announcements.py --init/--dry-run/--ping/--send-on-first-run`, `TEST_MODE=true`)도 그대로 동작합니다.
cron 으로 돌릴 때는 아래 예처럼 등록하세요 (경로는 환경에 맞게 수정).

```bash
7,37 * * * * cd /path/to/gsestest && .venv/bin/python -m gses_bot >> bot.log 2>&1
```

종료 코드: `0` 정상 · `1` Slack 전송 실패 또는 장애 기준 이상 연속 수집 실패 · `2` 설정 오류 · `3` state 파일 손상

## 테스트·린트

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

```bash
ruff check . && ruff format --check .
```

테스트는 실제 사이트에서 떠 온 HTML 픽스처(`tests/fixtures/`, 이메일·전화번호는 가상의 값으로 마스킹)로 파서·상태·전송·장애 시나리오를 검증합니다.
CI 는 Python 3.10–3.13 에서 테스트, Ruff, ShellCheck, actionlint, 패키지 설치 확인을 실행합니다.

```
.
├── gses_bot/
│   ├── cli.py          # 명령행 (run/init/ping/test-post/preview/digest/status), 생존 신호
│   ├── bot.py          # 오케스트레이션: 스캔 → 판정 → 필터 → 전송 → 리마인더 → 저장 → 장애 감시
│   ├── scraper.py      # 목록/상세 파서 (gses HTML · gsai WordPress RSS · snuai KBoard), 페이지 스캔
│   ├── deadlines.py    # 본문 마감 추출 (한/영 날짜, 기간, 요일 검증, 표 형식)
│   ├── documents.py    # 첨부 문서(HWP·HWPX·PDF) → 평문. 별도 프로세스에서 제한을 두고 실행
│   ├── duplicates.py   # 같은 공지 찾기: 여러 사이트에 함께 / 같은 게시판에 다시 올라온 글
│   ├── events.py       # 세미나·행사 일시·장소 추출 (회차, 취소, Zoom, 마감과 상호 배제)
│   ├── ai.py           # Claude API 요약 (선택)
│   ├── exports.py      # 마감 캘린더(.ics) · 새 글 피드(Atom) · 일정 페이지(schedule.md)
│   ├── messages.py     # Slack Block Kit 메시지 빌더
│   ├── slack.py        # Webhook/Bot Token 전송, 재시도·rate limit 처리
│   ├── state.py        # state.json v2 (원자적 저장, v1 마이그레이션, 정리)
│   ├── config.py       # 환경변수 설정
│   ├── boards.py       # 사이트·게시판 정의, URL, 사이트별 글 키(gsai-…, snuai-…)
│   └── report.py       # 실행 요약 (콘솔/Job Summary)
├── scripts/state_branch.sh          # bot-state 브랜치 복원/저장 (+ 구독 파일 공개)
├── scripts/watchdog.sh              # 봇이 멈췄으면 직접 실행 + 트리거별 실행 수
├── scripts/trigger_bot.sh           # 외부 cron/토큰 확인용 workflow_dispatch 호출
├── scripts/chain.sh                 # 대기 타이머 릴레이 (check: 켤지 판단, relay: 다음 실행 요청)
├── tests/                           # pytest + 실제 HTML 픽스처, 실제 글 86건 행사 정답 표본(events_corpus.json)
├── docs/                            # 운영·동작 방식·개발 문서
├── CHANGELOG.md · LICENSE
├── fetch_announcements.py           # v1 호환 진입점
└── .github/workflows/
    ├── check_announcements.yml      # 예약 실행·대기 타이머 릴레이·배포 시 즉시 실행 (+ 월요일 브리핑 기회)
    ├── watchdog.yml                 # 매시간 봇 생존 확인 (스케줄 이중화)
    └── ci.yml                       # 테스트(3.10–3.13)·린트·actionlint·패키지 설치 확인
```

## 추출 규칙을 고칠 때

1. 실제 공지의 원문 줄을 그대로 `tests/test_deadlines.py` / `tests/test_events.py` 에 테스트로 추가합니다.
2. `gses_bot/deadlines.py` 의 `RULES_VERSION` (행사는 `gses_bot/events.py` 의 `EVENT_RULES_VERSION`) 을 올립니다.
   운영 state 의 기존 항목은 다음 재확인에서 '변경' 알림 없이 조용히 갱신됩니다.
3. `tests/fixtures/events_corpus.json` (실제 글 86건 정답 표본) 회귀가 통과하는지 확인합니다.
4. 운영 state 복사본으로 dry-run 해 봅니다:

```bash
git show origin/bot-state:state.json > /tmp/state.json
```

```bash
GSES_STATE_FILE=/tmp/state.json python -m gses_bot run --dry-run
```
