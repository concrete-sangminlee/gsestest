"""scripts/*.sh 를 가짜 curl/gh 로 실행해 분기와 출력을 검증합니다 (GNU date 필요)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GNU_DATE = subprocess.run(["date", "-u", "-d", "-1 hours"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not GNU_DATE, reason="GNU date 가 필요합니다")


def fake_bin(tmp_path: Path, name: str, script: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    tool = bin_dir / name
    tool.write_text("#!/usr/bin/env bash\n" + script, encoding="utf-8")
    tool.chmod(0o755)
    return bin_dir


def run(script: str, tmp_path: Path, bin_dir: Path, **env: str) -> subprocess.CompletedProcess:
    full_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", **env}
    if "GSES_DISPATCH_TOKEN" not in env:
        full_env.pop("GSES_DISPATCH_TOKEN", None)  # 개발자 환경의 실제 토큰을 쓰지 않도록
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / script)],
        capture_output=True,
        text=True,
        env=full_env,
        cwd=tmp_path,
        check=False,
    )


# ---------------------------------------------------------------------- trigger_bot.sh
CURL = r"""
printf '%s\n' "$@" > "$CURL_LOG"
out=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; esac
  shift
done
echo '{"message":"x"}' > "$out"
printf '%s' "$FAKE_STATUS"
"""


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        ("204", 0, "실행을 요청했습니다"),
        ("401", 1, "만료"),
        ("403", 1, "Actions: Read and write"),
        ("404", 1, "Repository access"),
    ],
)
def test_trigger_bot_statuses(tmp_path, status, code, message):
    bin_dir = fake_bin(tmp_path, "curl", CURL)
    log = tmp_path / "curl.log"
    result = run(
        "trigger_bot.sh",
        tmp_path,
        bin_dir,
        GSES_DISPATCH_TOKEN="github_pat_test",
        FAKE_STATUS=status,
        CURL_LOG=str(log),
    )
    assert result.returncode == code
    assert message in (result.stdout + result.stderr)
    args = log.read_text(encoding="utf-8").splitlines()
    assert (
        "https://api.github.com/repos/concrete-sangminlee/gsestest/actions/workflows/check_announcements.yml/dispatches"
        in args
    )
    assert "Authorization: Bearer github_pat_test" in args
    assert '{"ref":"main","inputs":{"mode":"run","via":"cron"}}' in args
    # 응답 없는 API 때문에 cron 작업이 멈추지 않도록 시간 제한이 있어야 합니다.
    assert args[args.index("--max-time") + 1] == "30"
    assert args[args.index("--connect-timeout") + 1] == "10"


def test_trigger_bot_requires_token(tmp_path):
    bin_dir = fake_bin(tmp_path, "curl", "exit 99\n")
    result = run("trigger_bot.sh", tmp_path, bin_dir)
    assert result.returncode == 2 and "GSES_DISPATCH_TOKEN" in result.stderr


# ---------------------------------------------------------------------- watchdog.sh
GH = r"""
echo "gh $*" >> "$GH_LOG"
case "$*" in
  *"runs?per_page=1 "*|*"runs?per_page=1") echo "$FAKE_LAST" ;;
  *"created=%3E%3D"*) echo "GitHub 스케줄 3 · 외부 cron·수동 40" ;;
esac
"""


@pytest.mark.parametrize(("minutes_ago", "dispatched"), [(20, False), (90, True), (None, True)])
def test_watchdog_dispatch_decision(tmp_path, minutes_ago, dispatched):
    bin_dir = fake_bin(tmp_path, "gh", GH)
    log, summary = tmp_path / "gh.log", tmp_path / "summary.md"
    last = (
        ""
        if minutes_ago is None
        else subprocess.run(
            ["date", "-u", "-d", f"-{minutes_ago} minutes", "+%Y-%m-%dT%H:%M:%SZ"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    result = run(
        "watchdog.sh",
        tmp_path,
        bin_dir,
        GITHUB_REPOSITORY="o/r",
        GH_LOG=str(log),
        FAKE_LAST=last,
        GITHUB_STEP_SUMMARY=str(summary),
    )
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8")
    assert calls.count("--method PUT") == 2  # 봇 + 감시자 enable
    assert ("workflow run check_announcements.yml" in calls) is dispatched
    text = summary.read_text(encoding="utf-8")
    assert "최근 24시간 봇 실행: GitHub 스케줄 3 · 외부 cron·수동 40" in text
    assert ("직접 실행" in text) is dispatched


# ---------------------------------------------------------------------- state_branch.sh
def git(*args: str, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=env, check=True
    )
    return result.stdout.strip()


@pytest.fixture
def state_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git("init", "--quiet", "--bare", str(remote), cwd=tmp_path)
    git("init", "--quiet", str(work), cwd=tmp_path)
    (work / "README.md").write_text("main\n", encoding="utf-8")
    git("add", "README.md", cwd=work)
    git("commit", "--quiet", "-m", "init", cwd=work)
    git("remote", "add", "origin", str(remote), cwd=work)
    return work, remote


def state_branch(work: Path, command: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / "state_branch.sh"), command],
        capture_output=True,
        text=True,
        cwd=work,
        env={
            **os.environ,
            "GSES_STATE_FILE": str(work / ".state" / "state.json"),
            "STATE_RETRY_DELAY": "0",
            "GITHUB_REPOSITORY": "o/r",
            **env,
        },
        check=False,
    )


def test_state_branch_round_trip(state_repo):
    work, remote = state_repo
    first = state_branch(work, "restore")
    assert first.returncode == 0 and "아직 없습니다" in first.stdout

    state_file = work / ".state" / "state.json"
    state_file.write_text('{"version": 2, "seen": {"1": {}}}\n', encoding="utf-8")
    (work / ".state" / "deadlines.ics").write_text("BEGIN:VCALENDAR\r\n", encoding="utf-8")
    saved = state_branch(work, "save")
    assert saved.returncode == 0, saved.stderr
    assert "state 저장" in saved.stdout
    files = git("ls-tree", "--name-only", "bot-state", cwd=remote).split()
    assert files == ["README.md", "deadlines.ics", "state.json"]
    assert "1 posts tracked" in git("log", "-1", "--format=%s", "bot-state", cwd=remote)

    (work / ".state" / "schedule.md").write_text("# 일정\n\n| 마감 |\n", encoding="utf-8")
    assert "state 저장" in state_branch(work, "save").stdout
    readme = git("show", "bot-state:README.md", cwd=remote)
    assert readme.startswith("# 일정") and "이 브랜치의 파일" in readme

    unchanged = state_branch(work, "save")
    assert unchanged.returncode == 0 and "변경 없음" in unchanged.stdout
    assert git("rev-list", "--count", "bot-state", cwd=remote) == "2"

    state_file.unlink()
    restored = state_branch(work, "restore")
    assert restored.returncode == 0 and "state 복원" in restored.stdout
    assert '"1"' in state_file.read_text(encoding="utf-8")


def test_state_branch_fails_instead_of_resetting_when_remote_is_unreachable(state_repo):
    work, _ = state_repo
    git("remote", "set-url", "origin", str(work.parent / "missing.git"), cwd=work)
    result = state_branch(work, "restore")
    assert result.returncode == 1
    assert "접속할 수 없습니다" in result.stderr
    assert result.stderr.count("다시 시도합니다") == 2
    assert not (work / ".state" / "state.json").exists()


# ---------------------------------------------------------------------- chain.sh (대기 타이머 릴레이)
CHAIN_GH = r"""
echo "gh $*" >> "$GH_LOG"
case "$*" in
  *"environments/bot-chain"*)
    if [ -n "${FAKE_ENV_ABSENT:-}" ]; then echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi
    if [ -n "${FAKE_ENV_FAIL:-}" ]; then echo "gh: Server Error (HTTP 502)" >&2; exit 1; fi
    printf '%s' "$FAKE_ENV" ;;
  *"actions/runs/123/jobs"*)
    printf '{"jobs": [{"name": "공지 확인 및 전송", "completed_at": "%s"}]}' \
      "${FAKE_NOTIFY_DONE:-$FAKE_CREATED}" ;;
  *"actions/runs/123"*) printf '{"id": 123, "created_at": "%s"}' "$FAKE_CREATED" ;;
  *"runs?per_page=20"*) printf '%s' "$FAKE_RUNS" ;;
  *"--method POST"*) echo "dispatched" ;;
esac
"""
TIMER_25 = (
    '{"protection_rules": [{"id": 1, "node_id": "x", "type": "wait_timer", "wait_timer": 25}]}'
)


def minutes_ago(minutes: int) -> str:
    return subprocess.run(
        ["date", "-u", "-d", f"-{minutes} minutes", "+%Y-%m-%dT%H:%M:%SZ"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def chain(tmp_path: Path, command: str, **env: str) -> tuple[subprocess.CompletedProcess, str, str]:
    bin_dir = fake_bin(tmp_path, "gh", CHAIN_GH)
    # 인증 없는 조회도 실패하는 경우 (FAKE_CURL_CODE 가 있으면 그 HTTP 코드로 응답)
    fake_bin(tmp_path, "curl", 'printf "%s" "${FAKE_CURL_CODE:-}"; [ -n "${FAKE_CURL_CODE:-}" ]\n')
    log, output = tmp_path / "gh.log", tmp_path / "output.txt"
    log.touch()
    defaults = {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "123",
        "GH_LOG": str(log),
        "GITHUB_OUTPUT": str(output),
        "FAKE_ENV": TIMER_25,
        "FAKE_CREATED": minutes_ago(27),
        "FAKE_RUNS": '{"workflow_runs": []}',
        "CHAIN_RETRY_DELAY": "0",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "chain.sh"), command],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", **defaults, **env},
        cwd=tmp_path,
        check=False,
    )
    out = output.read_text(encoding="utf-8") if output.exists() else ""
    return result, log.read_text(encoding="utf-8"), out


@pytest.mark.parametrize(
    ("env", "ready"),
    [
        ({}, "true"),
        ({"FAKE_ENV": '{"protection_rules": []}'}, "false"),  # 타이머 없는 환경 (자동 생성 등)
        ({"FAKE_ENV": TIMER_25.replace("25", "3")}, "false"),  # 너무 짧은 타이머
        ({"FAKE_ENV_FAIL": "1"}, "false"),  # 환경 없음 / 조회 실패
        ({"MODE": "status"}, "false"),  # 정기 실행이 아닌 수동 모드
        ({"MODE": "digest"}, "true"),
    ],
)
def test_chain_check(tmp_path, env, ready):
    result, _, out = chain(tmp_path, "check", **env)
    assert result.returncode == 0, result.stderr
    assert f"ready={ready}" in out


def relay(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess, str]:
    result, calls, _ = chain(tmp_path, "relay", **env)
    return result, calls


def test_chain_relay_dispatches_next_run(tmp_path):
    result, calls = relay(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "--method POST repos/o/r/actions/workflows/check_announcements.yml/dispatches" in calls
    assert "inputs[mode]=run" in calls and "inputs[via]=chain" in calls


def test_chain_relay_stops_when_timer_was_not_applied(tmp_path):
    """대기 타이머 없이 바로 실행됐다면(1분 경과) 요청을 멈춰 연속 재실행 폭주를 막습니다."""
    result, calls = relay(tmp_path, FAKE_CREATED=minutes_ago(1))
    assert result.returncode == 0
    assert "--method POST" not in calls
    assert "적용되지 않았습니다" in result.stdout


def test_chain_relay_stops_when_timer_removed(tmp_path):
    result, calls = relay(tmp_path, FAKE_ENV='{"protection_rules": []}')
    assert result.returncode == 0 and "--method POST" not in calls


def test_chain_relay_yields_to_newer_regular_run(tmp_path):
    newer = json.dumps(
        {
            "workflow_runs": [
                {
                    "id": 200,
                    "created_at": minutes_ago(5),
                    "status": "waiting",
                    "conclusion": None,
                    "display_title": "GSES 봇 · run · schedule",
                }
            ]
        }
    )
    result, calls = relay(tmp_path, FAKE_RUNS=newer)
    assert result.returncode == 0 and "--method POST" not in calls
    assert "이어 가므로" in result.stdout


@pytest.mark.parametrize(
    "title_and_conclusion",
    [
        ("GSES 봇 · status · manual", "success"),  # 릴레이하지 않는 수동 모드
        ("GSES 봇 · run · schedule", "cancelled"),  # 동시 실행 제한으로 취소된 실행
    ],
)
def test_chain_relay_ignores_runs_that_will_not_continue(tmp_path, title_and_conclusion):
    title, conclusion = title_and_conclusion
    runs = json.dumps(
        {
            "workflow_runs": [
                {
                    "id": 200,
                    "created_at": minutes_ago(5),
                    "status": "completed",
                    "conclusion": conclusion,
                    "display_title": title,
                },
                {
                    "id": 123,
                    "created_at": minutes_ago(27),
                    "conclusion": None,
                    "display_title": "GSES 봇 · run · chain",
                },
            ]
        }
    )
    result, calls = relay(tmp_path, FAKE_RUNS=runs)
    assert result.returncode == 0, result.stderr
    assert "--method POST" in calls


def test_chain_relay_survives_transient_env_lookup_failure(tmp_path):
    """환경 조회가 일시적으로 실패해도(502) check 때 본 타이머로 이어 갑니다."""
    result, calls = relay(tmp_path, FAKE_ENV_FAIL="1", CHAIN_WAIT_HINT="25")
    assert result.returncode == 0, result.stderr
    assert "--method POST" in calls


def test_chain_relay_hint_does_not_bypass_elapsed_guard(tmp_path):
    _, calls = relay(tmp_path, FAKE_ENV_FAIL="1", CHAIN_WAIT_HINT="25", FAKE_CREATED=minutes_ago(1))
    assert "--method POST" not in calls


def test_chain_check_does_not_relay_when_lookup_fails(tmp_path):
    result, _, out = chain(tmp_path, "check", FAKE_ENV_FAIL="1")
    assert result.returncode == 0 and "ready=false" in out
    assert "조회하지 못해" in result.stdout


def test_chain_relay_does_not_yield_to_finished_newer_run(tmp_path):
    """자기 릴레이가 건너뛰어졌거나 실패한(이미 끝난) 최근 실행에 양보하면 릴레이가 끊깁니다."""
    runs = json.dumps(
        {
            "workflow_runs": [
                {
                    "id": 200,
                    "created_at": minutes_ago(20),
                    "status": "completed",
                    "conclusion": "success",
                    "display_title": "GSES 봇 · run · schedule",
                }
            ]
        }
    )
    _, calls = relay(tmp_path, FAKE_RUNS=runs)
    assert "--method POST" in calls


def test_chain_elapsed_is_measured_from_bot_job_end(tmp_path):
    """실행이 늦게 시작돼(생성 24분 후 봇 작업 종료) 타이머 없이 바로 온 경우를 잡아냅니다."""
    _, calls = relay(tmp_path, FAKE_CREATED=minutes_ago(24), FAKE_NOTIFY_DONE=minutes_ago(1))
    assert "--method POST" not in calls


def test_run_name_contract():
    """워크플로 run-name 이 만드는 제목을 chain.sh(정확히 일치)와 watchdog 집계가 읽을 수 있어야 합니다."""
    import re

    wf = (ROOT / ".github/workflows/check_announcements.yml").read_text(encoding="utf-8")
    assert "format('GSES 봇 · {0} · {1}', inputs.mode, inputs.via || 'manual')" in wf
    assert "format('GSES 봇 · run · {0}', github.event_name)" in wf
    assert "options: [manual, chain, watchdog, cron]" in wf
    chain_sh = (ROOT / "scripts/chain.sh").read_text(encoding="utf-8")
    pattern = re.search(r'fullmatch\(r"(.+?)"', chain_sh).group(1)
    for title, relays in [
        ("GSES 봇 · run · chain", True),
        ("GSES 봇 · digest · manual", True),
        ("GSES 봇 · run · schedule", True),
        ("GSES 봇 · run · workflow_dispatch", True),
        ("GSES 봇 · status · manual", False),
        ("GSES 봇 · dry-run · chain", False),
        ("GSES 봇 · status · x · run · y", False),
    ]:
        assert bool(re.fullmatch(pattern, title)) is relays, title


def test_manual_test_post_offers_every_board():
    from gses_bot.boards import BOARDS

    workflow = (ROOT / ".github/workflows/check_announcements.yml").read_text(encoding="utf-8")
    block = workflow.split("      board:\n", 1)[1].split("options: [", 1)[1].split("]", 1)[0]
    assert block.split(", ") == list(BOARDS)


def test_chain_check_is_quiet_when_the_environment_does_not_exist(tmp_path):
    """환경이 없다고(404) 확인됐으면, 인증 없는 조회가 한도(403)에 걸려도 경고를 남기지 않습니다."""
    env = {"FAKE_ENV_ABSENT": "1", "FAKE_CURL_CODE": "403"}
    result, _, out = chain(tmp_path, "check", **env)
    assert result.returncode == 0 and "ready=false" in out
    assert "::warning::" not in result.stdout
    # 이미 타이머를 확인하고 기다린 릴레이는 같은 응답에도 이어 갑니다
    _, calls = relay(tmp_path, **env, CHAIN_WAIT_HINT="25")
    assert "--method POST" in calls


def test_state_branch_keeps_the_schedule_page_when_no_exports_were_written(state_repo):
    work, remote = state_repo
    state_branch(work, "restore")
    (work / ".state" / "state.json").write_text('{"version": 2, "seen": {}}\n', encoding="utf-8")
    (work / ".state" / "schedule.md").write_text("# 일정\n", encoding="utf-8")
    state_branch(work, "save")
    (work / ".state" / "schedule.md").unlink()
    (work / ".state" / "state.json").unlink()
    state_branch(work, "restore")
    assert "변경 없음" in state_branch(work, "save").stdout
    assert git("show", "bot-state:README.md", cwd=remote).startswith("# 일정")
