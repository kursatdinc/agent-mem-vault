# Configuration

Precedence, lowest to highest: built-in defaults, the config file, environment variables.

## Config file

`$AGENT_MEM_VAULT_CONFIG` if set (the file must exist), otherwise
`~/.config/agent-mem-vault/config.yaml`. A missing default file is fine. The file must contain a
YAML mapping. A commented copy is in
[examples/config.yaml](https://github.com/kursatdinc/agent-mem-vault/blob/main/examples/config.yaml).

```yaml
vault: ~/agent-memory              # required here or in the environment
default_namespace: default         # used outside a git work tree
redact_secrets: true
features:
  visibility: true
  receipts: false
  companion: true
  hooks: false
  git_autocommit: false
companion:
  max_chars: 3000
```

## Settings

| Key | Environment variable | Default | Meaning |
|---|---|---|---|
| `vault` | `AGENT_MEM_VAULT_VAULT` | none, required | Path of the vault folder. `~` is expanded. |
| `default_namespace` | `AGENT_MEM_VAULT_DEFAULT_NAMESPACE` | `default` | Namespace for a call without one, when the server runs outside a git work tree. Inside one, such a call uses `project/<main checkout folder name>`, the same for every linked worktree. |
| `redact_secrets` | `AGENT_MEM_VAULT_REDACT_SECRETS` | `true` | Redact token, key and password patterns before anything is written. Accepts `true` or `false`. |
| `features.visibility` | none | `true` | `private` records stay out of the brief and of listings unless `include_private` is passed. |
| `features.receipts` | none | `false` | Adds the `receipt` kind and the `write_receipt` tool. |
| `features.companion` | none | `true` | Adds the `get_companion` and `update_companion` tools and the cards at the top of the brief. |
| `features.hooks` | none | `false` | Turns on the `hook session-start` and `hook stop` outputs. |
| `features.git_autocommit` | none | `false` | Commit each change in the vault's git repository, after fast-forwarding it to its upstream. Never pushes. |
| `companion.max_chars` | none | `3000` | Size cap for each companion card. |

A bad value is reported with the key that caused it, and the command exits with status 2.

## Features

### visibility (on by default)

A record has `visibility: public | internal | private` (default `internal`) and
`validity: valid | rejected`.

- `private` records never appear in `get_project_brief`. They appear in `search_memory`,
  `list_contexts` and `read_latest_context` only when `include_private` is true.
- `rejected` records stay on file but are left out of the brief, and listings mark them `[rejected]`.
  A rejection needs a `rejected_reason`.
- Change them with `update_memory`, or by editing the note in Obsidian.

### receipts

Immutable records of finished work: files and commits touched, plus optional harness and session.
Created with `write_receipt`. `update_memory` and `supersedes` refuse receipts. Without the feature,
`receipt/` folders are not scanned.

### companion (on by default)

Two short cards per namespace, `last-session` and `threads`, stored under
`<namespace>/_companion/`. `update_companion` replaces a card whole; a card over `max_chars` is
rejected with a request to compact it, and nothing is written. The threads card takes one
`- <branch or topic>: <status>; next: <step>` line per open thread. `get_project_brief` opens with
both cards. See [Memory Model](https://github.com/kursatdinc/agent-mem-vault/wiki/Memory-Model).

### hooks

`agent-mem-vault hook session-start --client claude|codex` prints the project brief (capped at 9000
characters, keeping a closing `Consolidation due` line) for the namespace
`project/<main checkout folder name>`, shared by every linked worktree of the repository. `hook stop`
prints a nudge to update the companion cards and to record a decision or risk only when one was made
or verified, once per change in the working tree of each worktree. Both stay silent outside a git work
tree or when the client says a stop hook is already active. With
the feature off both print nothing and exit 0. `hook print-config` works either way. Every hook path exits 0 on error and logs the reason to stderr,
so a hook never blocks your session.

### git_autocommit

After each write, if the vault is a git repository, the touched paths are committed with a message
like `avm: create decision 3f9a2c1e`. The server never pushes. The `.gitignore` entry for
`.agent-mem-vault/` that it adds is left for you to commit.

Before a write (`save_memory`, `update_memory`, `update_companion` and the other record tools) it
fetches the upstream, if the branch has one, and fast-forwards to it, so the new commit sits on the
latest state of a vault synced between machines. It never merges: with no network (the fetch gives
up after 5 seconds), local commits not yet pushed, or uncommitted changes in the way, the pull is
skipped with a line on stderr and the write goes ahead. Reconciling the two sides stays with the
job that syncs the vault.

## Command line

| Command | Purpose |
|---|---|
| `agent-mem-vault` | Run the MCP server over stdio. |
| `doctor` | Check config, vault, record counts, issues, legacy handoffs and git state. |
| `list`, `search QUERY` | Human-readable views. Filters: `--namespace`, `--agent`, `--limit`, `--kind`, `--tag`, `--include-private`, `--include-closed`. |
| `migrate --dry-run`, `migrate --apply` | Move 1.x handoff notes to `<namespace>/_archive/handoffs/`, then rebuild every hub, and commit when the vault is a git work tree. `--dry-run` only prints the moves. |
| `archive --dry-run`, `archive --apply` | Move every closed record (superseded, resolved, or replaced by another one) to `<namespace>/_archive/<kind>/`, rewrite every link in the vault that points at it, rebuild every hub, and commit as `avm: archive <n> closed records` when the vault is a git work tree. The server reads records only from kind folders, so an archived record leaves the brief, search (also with `--include-closed`) and `get_memory`. `--dry-run` only prints the moves. |
| `rebuild-hubs [SLUG ...]` | Rebuild the generated hub of each given namespace folder (for example `project-harbor-api`), or of every one when no folder is given, and print one line per file it wrote or removed. A namespace with no records and no companion cards loses its generated hub, and its folder once empty. An unknown folder is reported on stderr and skipped; the exit status is 0. With `features.git_autocommit` the changes are committed as `avm: rebuild hubs`. Run it after deleting or moving notes by hand, or from a vault sync script. |
| `hook ...` | Client hook entry points. |
| `--version` | Print the version. |

## Security defaults

Inputs are length limited and control characters are stripped. Paths that resolve outside the vault
are refused. Redaction covers GitHub and Slack tokens, `sk-` and Stripe style keys, AWS and Google API keys, JWTs,
private key blocks, `Bearer` tokens, the password in a URL (`scheme://user:password@host`), and
`api_key=`, `token=`, `secret=`, `passwd=` and `password=` assignments, including prefixed names such as
`access_token=`.
