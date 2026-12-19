import hashlib
import json
import sys
from pathlib import Path

from agent_mem_vault import git
from agent_mem_vault.config import load_config
from agent_mem_vault.format import format_brief
from agent_mem_vault.records import namespace_slug
from agent_mem_vault.runtime import open_store, repo_namespace
from agent_mem_vault.store import CONSOLIDATION_DUE
from agent_mem_vault.vault import Vault, log

CLIENTS = ("claude", "codex")
SESSION_START_LIMIT = 9000
TRUNCATION_NOTE = "\n[brief truncated]"
HOOK_TIMEOUT_SECONDS = 5
STOP_NUDGE = (
    "[agent-mem-vault] Work state changed since the last check. Before finishing, update the companion cards "
    "with update_companion: last_session (what this session did, what is unverified, the next step), and threads "
    "when a work thread opened or closed. Record a decision or risk with save_memory only when one was made or "
    "verified in this session. If nothing changed, say so in one line and stop."
)
CLIENT_SETTINGS_FILE = {"claude": "~/.claude/settings.json", "codex": "the hooks.json of your Codex setup"}


def run_hook(action: str, client: str) -> int:
    """Run one hook entry point. It always exits 0: a failing hook must never break the client session."""
    try:
        output = print_config(client) if action == "print-config" else _run_event(action, client)
    except Exception as error:
        log(f"hook {action} skipped: {error}")
        return 0
    if output:
        print(output)
    return 0


def print_config(client: str) -> str:
    """The settings snippet for a client. The CLI never edits client settings itself."""
    command = f"agent-mem-vault hook %s --client {client}"
    snippet = {
        "hooks": {
            event: [{"hooks": [{"type": "command", "command": command % action, "timeout": HOOK_TIMEOUT_SECONDS}]}]
            for event, action in (("SessionStart", "session-start"), ("Stop", "stop"))
        }
    }
    print(
        f"Merge this into {CLIENT_SETTINGS_FILE[client]} and set features.hooks: true in the config.", file=sys.stderr
    )
    return json.dumps(snippet, indent=2)


def _run_event(action: str, client: str) -> str:
    config = load_config()
    if not config.hooks:
        return ""
    payload = _read_payload()
    cwd = Path(payload["cwd"]) if isinstance(payload.get("cwd"), str) and payload["cwd"] else Path.cwd()
    namespace = repo_namespace(cwd)
    if namespace is None:
        return ""
    store = open_store(config)
    if action == "session-start":
        return _session_start(client, _capped(format_brief(store.get_project_brief(namespace))))
    if payload.get("stop_hook_active") is True or not _git_state_changed(store.vault, cwd, namespace):
        return ""
    return json.dumps({"decision": "block", "reason": STOP_NUDGE})


def _read_payload() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _capped(text: str) -> str:
    """Cut the brief to the hook limit, keeping a closing consolidation line: it is what triggers consolidation."""
    if len(text) <= SESSION_START_LIMIT:
        return text
    last_line = text.rsplit("\n", 1)[-1]
    tail = TRUNCATION_NOTE + (f"\n{last_line}" if last_line.startswith(CONSOLIDATION_DUE) else "")
    return text[: SESSION_START_LIMIT - len(tail)] + tail


def _session_start(client: str, context: str) -> str:
    if client == "claude":
        return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}})
    return context


def _git_state_changed(vault: Vault, cwd: Path, namespace: str) -> bool:
    """True once per change of (HEAD, working tree status) of this worktree; outside a work tree there is none."""
    if not git.inside_work_tree(cwd):
        return False
    worktree = hashlib.sha1(git.run_git(cwd, "rev-parse", "--show-toplevel").encode()).hexdigest()[:12]
    try:
        head = git.run_git(cwd, "rev-parse", "HEAD")
    except git.GitError:
        head = "no-commits"
    status = "\n".join(sorted(git.run_git(cwd, "status", "--porcelain").splitlines()))
    signature = f"{head}:{hashlib.sha1(status.encode()).hexdigest()}"
    marker = vault.state_dir / "state" / f"stop-{namespace_slug(namespace)}-{worktree}"
    if marker.is_file() and marker.read_text(encoding="utf-8") == signature:
        return False
    vault.ensure_state()
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(signature, encoding="utf-8")
    return True
