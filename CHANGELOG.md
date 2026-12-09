# 변경 이력

형식: 버전 · 날짜 · PR. 운영 데이터로 확인된 문제와 그 해결을 함께 적습니다.

## v2.10.1 · 2026-12-09
- 저장소 정리: README 를 처음 보는 사람 기준으로 재구성(515줄 → 167줄), 운영·동작 방식·개발 문서를 `docs/` 로 분리
- `CHANGELOG.md`, `LICENSE`(MIT, 기존 선언과 동일) 추가
- 테스트 픽스처의 실제 이메일·전화번호를 가상의 값으로 마스킹
- `pyproject.toml` 의존성 상한을 `requirements.txt` 와 맞춤, CI 에 `pip install .` 패키지 확인

## v2.10.0 · 2026-12-09 · [#14](https://github.com/concrete-sangminlee/gsestest/pull/14)
- 카드에 마감 최대 3건을 한 줄씩 표시 (이전: 가장 가까운 1건 + '외 N건')
- 캘린더 링크 제목 80자·장소 60자 제한 — 긴 한글 제목의 링크가 section 3000자에서 잘려 행사 링크가 사라지던 문제

## v2.9.0 · 2026-12-08 · [#13](https://github.com/concrete-sangminlee/gsestest/pull/13)
- 제목 변경 13건 이상이면 Slack 블록 상한 초과로 실행 전체가 죽던 문제 → 10건 + '외 N건'
- 푸시 알림 문구·장애 알림 이스케이프 (`R&D`, `<…>`, 오류 원문의 꺾쇠), 취소선과 `~` 충돌 제거
- 장소만 바뀐 행사 변경에 옛/새 장소 표시, 지난 일정 30일 캘린더 보관, 행사 캘린더 구독 버튼

## v2.8.0 · 2026-12-08 · [#12](https://github.com/concrete-sangminlee/gsestest/pull/12)
- 라이브 게시글 120건 감사(마감 정밀도 94.3%·재현율 93.0%)로 찾은 8개 패턴 수정:
  `∼` 물결, 계약·근무 기간, 공휴일·불가 안내, 영문 범위 시작, 표 행 이름, 제목 라벨, 괄호 속 시각, 행사 누락

## v2.7.1 · 2026-12-08 · [#11](https://github.com/concrete-sangminlee/gsestest/pull/11)
- 대기 타이머 릴레이 견고화: 일시 오류로 끊기지 않게, 끝난 실행에 양보하지 않게, API 재시도,
  설정 오류 시 릴레이 중단, 경과 시간은 봇 작업 종료부터, `via` 입력 선택지화

## v2.7.0 · 2026-12-08 · [#10](https://github.com/concrete-sangminlee/gsestest/pull/10)
- 코어 리뷰 6건: 제목+마감 동시 변경 알림 누락, 변경 알림 일부 실패 시 누락·중복, 삭제된 글의 재확인 독점·리마인더,
  종일 행사 리마인더 창, 옛 전체 제목, 수집 실패 실행의 state 정리

## v2.6.1 · 2026-12-02 · [#9](https://github.com/concrete-sangminlee/gsestest/pull/9)
- 행사 장소에 남던 빈 괄호 제거 (`비대면()` → `비대면`)

## v2.6.0 · 2026-12-02 · [#8](https://github.com/concrete-sangminlee/gsestest/pull/8)
- 대기 타이머 릴레이: `bot-chain` 환경의 대기 타이머만큼 러너 없이 기다렸다가 다음 실행 (외부 서비스 없이 약 27분 간격)
- 실측: 하루 5.8회, 최대 17.8시간 공백 (11/26~12/02)

## v2.5.0 · 2026-11-26 · [#7](https://github.com/concrete-sangminlee/gsestest/pull/7)
- `status` 점검표, 게시판 1쪽 0건을 장애로, 영구 Slack 오류에 조치 안내, CI 에 actionlint

## v2.4.0 · 2026-11-26 · [#6](https://github.com/concrete-sangminlee/gsestest/pull/6)
- 세미나·행사 일시·장소 추출 (카드 줄, 전날 리마인더, 취소·변경 알림, 주간 브리핑, `events.ics`)

## v2.3.2 · 2026-11-26 · [#5](https://github.com/concrete-sangminlee/gsestest/pull/5)
- 수동 브리핑 이중 발송, 새 글 카드와 리마인더 중복 해결, 리마인더 08시, 상태 저장 재시도, Actions Node 24

## v2.3.1 · 2026-11-12 · [#4](https://github.com/concrete-sangminlee/gsestest/pull/4)
- 통제·운행·공사·행사 기간을 마감으로 잡던 오탐 수정 (11/26 '내일 마감: 일반전형' 오알림 예방)

## v2.3.0 · 2026-11-09 · [#3](https://github.com/concrete-sangminlee/gsestest/pull/3)
- 외부 cron 지원, 주간 브리핑 자가 복구(예약 실행이 버려져도 그 주 안에 발송), Watchdog 강화
- 실측: 예약 실행이 하루 48회 중 약 5회만 실행 (11/05~11/09)

## v2.2.0 · 2026-11-05 · [#2](https://github.com/concrete-sangminlee/gsestest/pull/2)
- 마감 추출·리마인더, 본문 수정에 따른 마감 변경 감지, 캘린더 구독(.ics)·RSS, Watchdog, 주간 브리핑, AI 요약(선택)

## v2.0.0 · 2026-11-04
- 6개월 중단 원인 해결 및 전면 재작성
  - 원인: 공개 저장소는 60일 동안 활동이 없으면 예약 워크플로가 자동 중지됩니다
    (마지막 커밋 2026-03-09 + 60일 = 2026-05-08 중지). 기존 keepalive 는 자기 자신만 살려 둬 알림 워크플로를 지키지 못했습니다.
  - 매 실행 enable API 호출, 배포 시 즉시 실행, 상태를 만료 없는 `bot-state` 브랜치에 저장
  - v1 잠재 버그: `--init` 이 최신 글 1개만 기록해 다음 실행에서 나머지 19건이 한꺼번에 전송될 수 있었음 → 게시판별 기준점
- 4개 게시판, 실제 HTML 기반 파서, Block Kit 카드, 장애 감시, 테스트

## v1 · 2026-01 ~ 03
- 공지사항 게시판 → Slack Incoming Webhook, 30분 주기, Artifact 에 상태 저장, Keepalive 워크플로
