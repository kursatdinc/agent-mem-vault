from pathlib import Path

from agent_mem_vault import git
from agent_mem_vault.config import Config
from agent_mem_vault.records import KINDS, RECEIPT_KIND
from agent_mem_vault.store import Store
from agent_mem_vault.vault import Vault


def repo_namespace(cwd: Path) -> str | None:
    """`project/<repository name>` for a directory inside a git work tree, else None.

    The name comes from the first entry of `git worktree list`, so every linked worktree of a repository
    resolves to the same namespace as its main checkout. When that entry is a bare repository, the name is
    its folder without `.git`, or its parent folder for a hidden one such as `.bare`.
    """
    if not git.inside_work_tree(cwd):
        return None
    try:
        first, *rest = git.run_git(cwd, "worktree", "list", "--porcelain").splitlines()
    except git.GitError:
        return None
    main = Path(first.removeprefix("worktree "))
    if rest[:1] == ["bare"]:
        return f"project/{main.parent.name if main.name.startswith('.') else main.name.removesuffix('.git')}"
    return f"project/{main.name}"


def open_vault(config: Config) -> Vault:
    return Vault(config.vault, kinds=(*KINDS, RECEIPT_KIND) if config.receipts else KINDS)


def open_store(config: Config) -> Store:
    """A store whose default namespace is the repository of the working directory, else the configured one."""
    return Store(
        open_vault(config),
        repo_namespace(Path.cwd()) or config.default_namespace,
        config.redact_secrets,
        git_autocommit=config.git_autocommit,
        companion_max_chars=config.companion_max_chars if config.companion else None,
        visibility_filter=config.visibility,
    )
