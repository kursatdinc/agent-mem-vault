import io
import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime

import pytest

from agent_mem_vault.cli import main
from agent_mem_vault.store import Store

HOOKS_ON = "features:\n  hooks: true\n"
STOP_NUDGE_TEXT = (
    "[agent-mem-vault] Work state changed since the last check. Before finishing, update the companion cards "
    "with update_companion: last_session (what this session did, what is unverified, the next step), and threads "
    "when a work thread opened or closed. Record a decision or risk with save_memory only when one was made or "
    "verified in this session. If nothing changed, say so in one line and stop."
)


def git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=Tester", "-c", "user.email=tester@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def hooks_vault(configured_vault, tmp_path):
    (tmp_path / "config.yaml").write_text(HOOKS_ON, encoding="utf-8")
    return configured_vault


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "demo-repo"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "commit", "-q", "--allow-empty", "-m", "initial")
    return root


def run_cli(monkeypatch, capsys, argv, payload=None, raw=None):
    text = raw if raw is not None else json.dumps(payload or {})
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def save_snapshot(vault, namespace, content="Snapshot body.", clock=None):
    store = Store(vault) if clock is None else Store(vault, clock=clock)
    return store.create_snapshot(agent="a", title="Demo state", content=content, namespace=namespace)


def brief_of(snapshot):
    return (
        f"**Project brief for {snapshot.namespace}**\n\n"
        f"## Snapshot: Demo state ({snapshot.created[:10]}, id {snapshot.id[:8]})\nSnapshot body."
    )


def test_session_start_for_claude_prints_the_brief_as_hook_json_for_the_git_root_namespace(
    hooks_vault, repo, monkeypatch, capsys
):
    snapshot = save_snapshot(hooks_vault, "project/demo-repo")

    code, out, _ = run_cli(
        monkeypatch, capsys, ["hook", "session-start", "--client", "claude"], {"cwd": str(repo / "src")}
    )

    assert code == 0
    assert json.loads(out) == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": brief_of(snapshot)}
    }


def test_session_start_for_codex_prints_plain_text(hooks_vault, repo, monkeypatch, capsys):
    snapshot = save_snapshot(hooks_vault, "project/demo-repo")

    code, out, _ = run_cli(monkeypatch, capsys, ["hook", "session-start", "--client", "codex"], {"cwd": str(repo)})

    assert code == 0
    assert out == brief_of(snapshot) + "\n"


def test_session_start_in_a_linked_worktree_prints_the_brief_of_its_main_work_tree(
    hooks_vault, repo, tmp_path, monkeypatch, capsys
):
    snapshot = save_snapshot(hooks_vault, "project/demo-repo")
    worktree = tmp_path / "feat-login"
    git(repo, "worktree", "add", "-q", "-b", "feat/login", str(worktree))

    _, out, _ = run_cli(monkeypatch, capsys, ["hook", "session-start", "--client", "codex"], {"cwd": str(worktree)})

    assert out == brief_of(snapshot) + "\n"


def test_session_start_prints_nothing_outside_a_git_repository(hooks_vault, tmp_path, monkeypatch, capsys):
    plain = tmp_path / "plain-dir"
    plain.mkdir()
    save_snapshot(hooks_vault, "project/plain-dir")

    result = run_cli(monkeypatch, capsys, ["hook", "session-start", "--client", "codex"], {"cwd": str(plain)})

    assert result == (0, "", "")


def test_the_session_context_is_capped_at_9000_characters(hooks_vault, repo, monkeypatch, capsys):
    save_snapshot(hooks_vault, "project/demo-repo", content="z" * 20_000)

    _, out, _ = run_cli(monkeypatch, capsys, ["hook", "session-start", "--client", "claude"], {"cwd": str(repo)})

    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert len(context) == 9000
    assert context.endswith("zzz\n[brief truncated]")


def test_a_capped_brief_keeps_its_consolidation_line(hooks_vault, repo, monkeypatch, capsys):
    save_snapshot(
        hooks_vault, "project/demo-repo", content="z" * 20_000, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC)
    )

    _, out, _ = run_cli(monkeypatch, capsys, ["hook", "session-start", "--client", "codex"], {"cwd": str(repo)})

    assert len(out) == 9001
    assert re.search(r"zzz\n\[brief truncated\]\nConsolidation due: latest snapshot is \d+ days old\n\Z", out)


def test_hooks_print_nothing_and_exit_zero_while_the_feature_is_off(configured_vault, repo, monkeypatch, capsys):
    save_snapshot(configured_vault, "project/demo-repo")

    for action in ("session-start", "stop"):
        code, out, err = run_cli(monkeypatch, capsys, ["hook", action, "--client", "claude"], {"cwd": str(repo)})
        assert (code, out, err) == (0, "", "")


def test_every_failure_still_exits_zero_with_the_reason_on_stderr(hooks_vault, repo, tmp_path, monkeypatch, capsys):
    argv = ["hook", "session-start", "--client", "codex"]
    monkeypatch.setenv("AGENT_MEM_VAULT_VAULT", str(tmp_path / "missing-vault"))
    missing_vault = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo)})
    monkeypatch.delenv("AGENT_MEM_VAULT_VAULT")
    no_vault_setting = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo)})
    monkeypatch.setenv("AGENT_MEM_VAULT_VAULT", str(hooks_vault.root))
    monkeypatch.chdir(repo)
    garbage_payload = run_cli(monkeypatch, capsys, argv, raw="not json")

    assert missing_vault == (
        0,
        "",
        f"agent-mem-vault: hook session-start skipped: vault path is not a directory: {tmp_path / 'missing-vault'}\n",
    )
    assert no_vault_setting[0:2] == (0, "")
    assert "vault is not configured" in no_vault_setting[2]
    assert garbage_payload[0] == 0
    assert garbage_payload[1].endswith("No saved memory found for namespace: project/demo-repo\n")


def test_stop_nudges_once_per_git_state_change(hooks_vault, repo, monkeypatch, capsys):
    argv = ["hook", "stop", "--client", "claude"]
    payload = {"cwd": str(repo)}

    first = run_cli(monkeypatch, capsys, argv, payload)
    repeated = run_cli(monkeypatch, capsys, argv, payload)
    (repo / "notes.txt").write_text("edit", encoding="utf-8")
    dirtied = run_cli(monkeypatch, capsys, argv, payload)
    dirtied_again = run_cli(monkeypatch, capsys, argv, payload)
    git(repo, "add", "notes.txt")
    git(repo, "commit", "-q", "-m", "add notes")
    committed = run_cli(monkeypatch, capsys, argv, payload)

    block = json.dumps({"decision": "block", "reason": STOP_NUDGE_TEXT}) + "\n"
    assert first == (0, block, "")
    assert repeated == (0, "", "")
    assert dirtied == (0, block, "")
    assert dirtied_again == (0, "", "")
    assert committed == (0, block, "")
    assert len(list((hooks_vault.root / ".agent-mem-vault" / "state").glob("stop-project-demo-repo-*"))) == 1


def test_stop_keeps_a_separate_state_for_each_worktree_of_one_repository(
    hooks_vault, repo, tmp_path, monkeypatch, capsys
):
    argv = ["hook", "stop", "--client", "claude"]
    worktree = tmp_path / "feat-login"
    git(repo, "worktree", "add", "-q", "-b", "feat/login", str(worktree))

    main_first = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo)})
    worktree_first = run_cli(monkeypatch, capsys, argv, {"cwd": str(worktree)})
    main_again = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo)})
    worktree_again = run_cli(monkeypatch, capsys, argv, {"cwd": str(worktree)})

    block = json.dumps({"decision": "block", "reason": STOP_NUDGE_TEXT}) + "\n"
    assert (main_first, worktree_first) == ((0, block, ""), (0, block, ""))
    assert (main_again, worktree_again) == ((0, "", ""), (0, "", ""))


def test_stop_for_codex_prints_the_block_json_and_respects_an_active_stop_hook(hooks_vault, repo, monkeypatch, capsys):
    argv = ["hook", "stop", "--client", "codex"]

    reentrant = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo), "stop_hook_active": True})
    nudged = run_cli(monkeypatch, capsys, argv, {"cwd": str(repo)})

    assert reentrant == (0, "", "")
    assert nudged == (0, json.dumps({"decision": "block", "reason": STOP_NUDGE_TEXT}) + "\n", "")
    assert "handoff" not in nudged[1].lower()


def test_stop_stays_silent_outside_a_git_work_tree(hooks_vault, tmp_path, monkeypatch, capsys):
    plain = tmp_path / "not-a-repo"
    plain.mkdir()

    result = run_cli(monkeypatch, capsys, ["hook", "stop", "--client", "claude"], {"cwd": str(plain)})

    assert result == (0, "", "")


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_print_config_prints_the_settings_snippet_and_never_touches_client_settings(
    configured_vault, tmp_path, monkeypatch, capsys, client
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    code, out, err = run_cli(monkeypatch, capsys, ["hook", "print-config", "--client", client])

    command = f"agent-mem-vault hook %s --client {client}"
    assert code == 0
    assert json.loads(out) == {
        "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": command % "session-start", "timeout": 5}]}],
            "Stop": [{"hooks": [{"type": "command", "command": command % "stop", "timeout": 5}]}],
        }
    }
    assert err.startswith("Merge this into ")
    assert not (tmp_path / "home").exists()


def write_generated_vault(root, count):
    for index in range(count):
        namespace = f"project-p{index % 5}"
        created = f"2026-01-{index % 28 + 1:02d}T10:{index // 60 % 60:02d}:{index % 60:02d}Z"
        kind = ("note", "decision", "risk", "task")[index % 4]
        folder = root / namespace / kind
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{created[:10]}-record-{index}-{index:08x}.md").write_text(
            f"---\nid: {index:08x}-0000-4000-8000-000000000000\nkind: {kind}\nnamespace: project/p{index % 5}\n"
            f"agent: gen\ntitle: Generated record {index}\ncreated: {created}\nupdated: {created}\nrevision: 1\n"
            f"visibility: internal\nvalidity: valid\ntags: [bulk]\n---\n{'Body text of a generated record. ' * 8}\n",
            encoding="utf-8",
        )


def test_session_start_finishes_within_the_hook_timeout_on_a_5000_record_vault(tmp_path):
    vault_root = tmp_path / "big-vault"
    vault_root.mkdir()
    write_generated_vault(vault_root, 5000)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(HOOKS_ON, encoding="utf-8")
    payload = json.dumps({"cwd": str(tmp_path / "p1")})
    (tmp_path / "p1").mkdir()
    git(tmp_path / "p1", "init", "-q", "-b", "main")
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "AGENT_MEM_VAULT_VAULT": str(vault_root),
        "AGENT_MEM_VAULT_CONFIG": str(config_file),
    }

    timings = []
    for _ in range(3):
        started = time.perf_counter()
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from agent_mem_vault.cli import run; run()",
                "hook",
                "session-start",
                "--client",
                "claude",
            ],
            input=payload,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        timings.append(time.perf_counter() - started)

    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert result.returncode == 0
    assert context.startswith("**Project brief for project/p1**\n\n## Active records\n- [")
    assert context.count("\n- [") == 10
    assert context.endswith("- ... and 990 more\n\nConsolidation due: no snapshot yet and 1000 active records")
    # The generated client config gives hooks 5 s; the best of three runs keeps a busy CI runner from failing it.
    assert min(timings) < 3.0
