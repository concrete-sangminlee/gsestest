#!/usr/bin/env bash
# 대기 타이머 릴레이: 봇 실행이 끝나면 Environment 대기 타이머(예: 25분)만큼 기다렸다가 다음 실행을 요청합니다.
#
# GitHub 예약 실행(cron)은 부하가 높으면 버려집니다 (2026-11 실측: 하루 5~6회, 최대 18시간 공백).
# 대기 타이머는 기다리는 동안 러너를 쓰지 않고(과금 시간에도 들어가지 않음) 저장소 안에서 간격을 만들 수 있는
# 유일한 방법입니다. 저장소 관리자가 Settings → Environments 에서 대기 타이머가 있는 환경을 한 번 만들어 두면
# 켜지고, 없으면 아무 일도 하지 않습니다.
#
#   scripts/chain.sh check   # 릴레이를 걸어도 되는지 → $GITHUB_OUTPUT 에 ready=true|false, wait=<분>
#   scripts/chain.sh relay   # (대기 후) 다른 실행이 이어 가고 있지 않으면 다음 실행 요청
#
# 안전장치 (잘못 설정돼도 연속 재실행 폭주가 생기지 않게):
#   - 환경이 없거나 대기 타이머가 CHAIN_MIN_WAIT(기본 10)분보다 짧으면 릴레이 안 함
#     (없는 환경을 워크플로가 참조하면 보호 규칙 없이 자동 생성되므로 check 에서 먼저 막음)
#   - relay 시점에 실제로 대기 타이머만큼 시간이 흘렀는지 확인 (타이머가 적용되지 않았으면 멈춤)
#   - 이 실행보다 나중에 시작된 run/digest 실행이 있으면 그쪽이 이어 가므로 요청하지 않음 (릴레이는 하나만)
set -euo pipefail

: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY 가 필요합니다}"
ENVIRONMENT="${CHAIN_ENVIRONMENT:-bot-chain}"
MIN_WAIT="${CHAIN_MIN_WAIT:-10}"
BOT_WORKFLOW="${BOT_WORKFLOW:-check_announcements.yml}"
CHAIN_REF="${CHAIN_REF:-main}"
API="${GITHUB_API_URL:-https://api.github.com}"
OUTPUT="${GITHUB_OUTPUT:-/dev/null}"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"

json_get() {  # json_get '<python expression on d>'  (stdin: JSON)
  python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"
}

# 환경의 대기 타이머(분). 환경이 없으면(404) 0, 조회 자체가 실패하면(5xx·네트워크) -1.
RETRY_DELAY="${CHAIN_RETRY_DELAY:-5}"
wait_timer() {
  local body err attempt code absent=0
  err="$(mktemp)"
  for attempt in 1 2 3; do
    if body="$(gh api "repos/${GITHUB_REPOSITORY}/environments/${ENVIRONMENT}" 2>"$err")"; then
      rm -f "$err"
      printf '%s' "$body" | json_get \
        'max([r.get("wait_timer") or 0 for r in d.get("protection_rules") or [] if r.get("type") == "wait_timer"], default=0)' \
        2>/dev/null || echo -1
      return 0
    fi
    echo "   (환경 조회 ${attempt}/3: $(head -c 200 "$err" | tr '\n' ' '))" >&2
    if grep -q 'HTTP 404' "$err"; then
      absent=1
      break
    fi
    [ "$attempt" -lt 3 ] && sleep $((RETRY_DELAY * attempt))
  done
  # 토큰으로 못 읽을 때(404 포함) 공개 저장소는 인증 없이 확인
  code="$(curl -sS -o "$err" -w '%{http_code}' --max-time 20 \
    "${API}/repos/${GITHUB_REPOSITORY}/environments/${ENVIRONMENT}" 2>/dev/null)" || code=000
  case "$code" in
    200) json_get 'max([r.get("wait_timer") or 0 for r in d.get("protection_rules") or [] if r.get("type") == "wait_timer"], default=0)' \
           <"$err" 2>/dev/null || echo -1 ;;
    404) echo 0 ;;
    403 | 429)
      # 공유 러너 IP 는 인증 없는 호출 한도에 자주 걸립니다 → 토큰이 404(없음)라고 답했으면 그 답을 씁니다.
      # 앞서 타이머를 확인한 릴레이(힌트 있음)는 끊지 않도록 '조회 실패'로 둡니다.
      echo "   (인증 없이 조회: HTTP ${code})" >&2
      if [ "$absent" -eq 1 ] && [ -z "${CHAIN_WAIT_HINT:-}" ]; then echo 0; else echo -1; fi
      ;;
    *) echo "   (인증 없이 조회: HTTP ${code})" >&2; echo -1 ;;
  esac
  rm -f "$err"
}

retry_gh() {  # 읽기 전용 GET 을 일시적 오류에 대비해 3번까지 시도
  local attempt
  for attempt in 1 2 3; do
    if gh api "$1"; then
      return 0
    fi
    [ "$attempt" -lt 3 ] && sleep $((RETRY_DELAY * attempt))
  done
  return 1
}

check() {
  local mode="${MODE:-run}" timer
  case "$mode" in
    run | digest) ;;
    *)
      echo "ℹ️  mode=${mode} → 릴레이하지 않습니다"
      echo "ready=false" >> "$OUTPUT"
      return 0
      ;;
  esac
  timer="$(wait_timer)"
  echo "wait=${timer}" >> "$OUTPUT"
  if [ "$timer" -lt 0 ]; then
    echo "::warning::'${ENVIRONMENT}' 환경을 조회하지 못해 이번 실행은 릴레이하지 않습니다 (다른 실행이 이어 감)"
    echo "ready=false" >> "$OUTPUT"
  elif [ "$timer" -ge "$MIN_WAIT" ]; then
    echo "🔁 '${ENVIRONMENT}' 대기 타이머 ${timer}분 → 끝나면 다음 실행을 요청합니다"
    echo "ready=true" >> "$OUTPUT"
  else
    echo "ℹ️  '${ENVIRONMENT}' 환경의 대기 타이머가 없거나 ${MIN_WAIT}분 미만(${timer}) → 릴레이 꺼짐 (docs/OPERATIONS.md '대기 타이머 릴레이')"
    echo "ready=false" >> "$OUTPUT"
  fi
}

relay() {
  : "${GITHUB_RUN_ID:?GITHUB_RUN_ID 가 필요합니다}"
  local timer created elapsed newer
  {
    echo "## 🔁 대기 타이머 릴레이"
    echo ""
  } >> "$SUMMARY"

  timer="$(wait_timer)"
  if [ "$timer" -lt 0 ] && [ "${CHAIN_WAIT_HINT:-0}" -ge "$MIN_WAIT" ]; then
    # 일시적 조회 실패로 체인을 끊지 않음: check 때 본 값을 쓰고, 아래 경과 시간 검사가 폭주를 막음
    echo "::warning::환경 조회 실패 → check 시점 값 ${CHAIN_WAIT_HINT}분으로 진행합니다"
    timer="$CHAIN_WAIT_HINT"
  fi
  if [ "$timer" -lt "$MIN_WAIT" ]; then
    echo "::notice::'${ENVIRONMENT}' 대기 타이머가 없어져(${timer}분) 릴레이를 멈춥니다"
    echo "- 대기 타이머가 없어 멈춤" >> "$SUMMARY"
    return 0
  fi

  created="$(retry_gh "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}" | json_get 'd["created_at"]')"
  # 경과 시간은 봇 작업(notify)이 끝난 시각부터 잽니다. 실행 생성 시각부터 재면 러너 대기·동시성 대기로
  # 늦게 시작한 실행에서 '타이머가 적용됐다'고 잘못 판단할 수 있습니다.
  local since
  since="$(retry_gh "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}/jobs" | json_get \
    'max([j["completed_at"] for j in d.get("jobs", []) if j.get("name") == "공지 확인 및 전송" and j.get("completed_at")], default="")' \
    2>/dev/null || true)"
  since="${since:-$created}"
  elapsed=$(( ($(date -u +%s) - $(date -u -d "$since" +%s)) / 60 ))
  if [ "$elapsed" -lt $(( timer - 2 )) ]; then
    # 타이머가 적용되지 않은 채 바로 실행됨 → 계속 요청하면 1~2분마다 재실행이 이어지므로 멈춤
    echo "::warning::대기 타이머(${timer}분)가 적용되지 않았습니다 (실행 후 ${elapsed}분) → 릴레이를 멈춥니다"
    echo "- ⚠️ 대기 타이머가 적용되지 않아 멈춤 (실행 후 ${elapsed}분)" >> "$SUMMARY"
    return 0
  fi

  # 이 실행보다 나중에 시작된 정기 실행(run/digest)이 있으면 그 실행의 릴레이가 이어 갑니다.
  newer="$(retry_gh "repos/${GITHUB_REPOSITORY}/actions/workflows/${BOT_WORKFLOW}/runs?per_page=20" \
    | CREATED="$created" RUN_ID="$GITHUB_RUN_ID" json_get '
sum(
    1
    for r in d.get("workflow_runs", [])
    if r["created_at"] > __import__("os").environ["CREATED"]
    and str(r["id"]) != __import__("os").environ["RUN_ID"]
    and r.get("status") != "completed"
    and __import__("re").fullmatch(r"GSES 봇 · (run|digest) · [a-z_]+", r.get("display_title") or "")
)')"
  if [ "$newer" -gt 0 ]; then
    echo "ℹ️  더 최근 실행 ${newer}건이 이어 가므로 요청하지 않습니다"
    echo "- 더 최근 실행이 이어 감 (요청 안 함)" >> "$SUMMARY"
    return 0
  fi

  local attempt
  for attempt in 1 2 3; do
    if gh api --method POST "repos/${GITHUB_REPOSITORY}/actions/workflows/${BOT_WORKFLOW}/dispatches" \
      -f ref="$CHAIN_REF" -f 'inputs[mode]=run' -f 'inputs[via]=chain' >/dev/null; then
      break
    fi
    if [ "$attempt" -eq 3 ]; then
      echo "::error::다음 실행 요청 실패 → 예약 실행/Watchdog 이 이어 갈 때까지 릴레이가 멈춥니다"
      exit 1
    fi
    sleep $((RETRY_DELAY * attempt * 2))
  done
  echo "✅ ${timer}분 대기 후 다음 실행을 요청했습니다 (실행 후 ${elapsed}분)"
  echo "- ✅ 다음 실행 요청 (대기 ${timer}분, 실행 후 ${elapsed}분)" >> "$SUMMARY"
}

case "${1:-}" in
  check) check ;;
  relay) relay ;;
  *) echo "usage: $0 check|relay" >&2; exit 2 ;;
esac
