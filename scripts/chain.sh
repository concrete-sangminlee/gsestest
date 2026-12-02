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

# 환경의 대기 타이머(분). 환경이 없거나 읽을 수 없으면 0.
wait_timer() {
  local body err
  err="$(mktemp)"
  # 진단: 환경이 없으면 404, 토큰 권한 문제면 403 — 로그(stderr)에 남겨 원인을 바로 알 수 있게 합니다.
  if ! body="$(gh api "repos/${GITHUB_REPOSITORY}/environments/${ENVIRONMENT}" 2>"$err")"; then
    echo "   (환경 조회: $(head -c 200 "$err" | tr '\n' ' '))" >&2
    if ! body="$(curl -fsS --max-time 20 "${API}/repos/${GITHUB_REPOSITORY}/environments/${ENVIRONMENT}" 2>"$err")"; then
      echo "   (인증 없이 조회: $(head -c 200 "$err" | tr '\n' ' '))" >&2
      rm -f "$err"
      echo 0
      return 0
    fi
  fi
  rm -f "$err"
  printf '%s' "$body" | json_get \
    'max([r.get("wait_timer") or 0 for r in d.get("protection_rules") or [] if r.get("type") == "wait_timer"], default=0)' \
    2>/dev/null || echo 0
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
  if [ "$timer" -ge "$MIN_WAIT" ]; then
    echo "🔁 '${ENVIRONMENT}' 대기 타이머 ${timer}분 → 끝나면 다음 실행을 요청합니다"
    echo "ready=true" >> "$OUTPUT"
  else
    echo "ℹ️  '${ENVIRONMENT}' 환경의 대기 타이머가 없거나 ${MIN_WAIT}분 미만(${timer}) → 릴레이 꺼짐 (README '대기 타이머 릴레이')"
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
  if [ "$timer" -lt "$MIN_WAIT" ]; then
    echo "::notice::'${ENVIRONMENT}' 대기 타이머가 없어져(${timer}분) 릴레이를 멈춥니다"
    echo "- 대기 타이머가 없어 멈춤" >> "$SUMMARY"
    return 0
  fi

  created="$(gh api "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}" | json_get 'd["created_at"]')"
  elapsed=$(( ($(date -u +%s) - $(date -u -d "$created" +%s)) / 60 ))
  if [ "$elapsed" -lt $(( timer - 2 )) ]; then
    # 타이머가 적용되지 않은 채 바로 실행됨 → 계속 요청하면 1~2분마다 재실행이 이어지므로 멈춤
    echo "::warning::대기 타이머(${timer}분)가 적용되지 않았습니다 (실행 후 ${elapsed}분) → 릴레이를 멈춥니다"
    echo "- ⚠️ 대기 타이머가 적용되지 않아 멈춤 (실행 후 ${elapsed}분)" >> "$SUMMARY"
    return 0
  fi

  # 이 실행보다 나중에 시작된 정기 실행(run/digest)이 있으면 그 실행의 릴레이가 이어 갑니다.
  newer="$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/${BOT_WORKFLOW}/runs?per_page=20" \
    | CREATED="$created" RUN_ID="$GITHUB_RUN_ID" json_get '
sum(
    1
    for r in d.get("workflow_runs", [])
    if r["created_at"] > __import__("os").environ["CREATED"]
    and str(r["id"]) != __import__("os").environ["RUN_ID"]
    and (r.get("conclusion") or "") != "cancelled"
    and __import__("re").search(r"· (run|digest) ·", r.get("display_title") or "")
)')"
  if [ "$newer" -gt 0 ]; then
    echo "ℹ️  더 최근 실행 ${newer}건이 이어 가므로 요청하지 않습니다"
    echo "- 더 최근 실행이 이어 감 (요청 안 함)" >> "$SUMMARY"
    return 0
  fi

  gh api --method POST "repos/${GITHUB_REPOSITORY}/actions/workflows/${BOT_WORKFLOW}/dispatches" \
    -f ref="$CHAIN_REF" -f 'inputs[mode]=run' -f 'inputs[via]=chain' >/dev/null
  echo "✅ ${timer}분 대기 후 다음 실행을 요청했습니다 (실행 후 ${elapsed}분)"
  echo "- ✅ 다음 실행 요청 (대기 ${timer}분, 실행 후 ${elapsed}분)" >> "$SUMMARY"
}

case "${1:-}" in
  check) check ;;
  relay) relay ;;
  *) echo "usage: $0 check|relay" >&2; exit 2 ;;
esac
