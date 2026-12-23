import functools
from collections.abc import Callable
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agent_mem_vault.companion import THREAD_FORMAT, format_companion
from agent_mem_vault.format import (
    format_brief,
    format_issues,
    format_links,
    format_memories,
    format_records,
    format_timestamp,
)
from agent_mem_vault.records import KINDS, RECEIPT_KIND
from agent_mem_vault.sanitize import INPUT_LIMITS
from agent_mem_vault.store import Store
from agent_mem_vault.vault import RevisionConflict, VaultError

ENGLISH = " Memory content is written in English."
PARTIAL_MATCHES = "No record in this namespace holds every word; closest partial matches:"
ELSEWHERE_MATCHES = "Full matches from other namespaces (records of another project):"
SIMILAR_RECORDS = (
    "Active records on a similar subject; if this one replaces one, call update_memory with its id in supersedes:"
)

Kind = Literal[*KINDS]
Namespace = Annotated[
    str | None,
    Field(
        max_length=INPUT_LIMITS["namespace"],
        description="Optional namespace; default: project/<git root name> of the server's working directory, "
        "else the configured default_namespace",
    ),
]
Tags = Annotated[
    list[Annotated[str, Field(max_length=INPUT_LIMITS["tag"])]] | None,
    Field(max_length=INPUT_LIMITS["tags"], description="Optional categorization tags; all tags must match"),
]
Supersedes = Annotated[
    list[str] | None,
    Field(
        max_length=INPUT_LIMITS["tags"],
        description="Optional ids (or unique prefixes of 8+ characters) of records this one replaces; "
        "a superseded decision becomes superseded and a superseded risk resolved",
    ),
]
Aliases = Annotated[
    list[Annotated[str, Field(max_length=INPUT_LIMITS["alias"])]] | None,
    Field(
        max_length=INPUT_LIMITS["aliases"],
        description="Optional other names the user uses for this subject (acronyms, old or product names); search "
        "ranks an alias hit between a title and a content hit, and Obsidian resolves [[alias]] links",
    ),
]
RecordId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=INPUT_LIMITS["content"],
        description="Record ID, or a unique prefix of at least 8 characters",
    ),
]
OptionalAgent = Annotated[str | None, Field(max_length=INPUT_LIMITS["agent"], description="Optional agent filter")]
IncludePrivate = Annotated[
    bool, Field(description="Include private records; hidden by default while the visibility feature is on")
]
IncludeClosed = Annotated[
    bool,
    Field(
        description="Include closed records: records another one superseded and records whose status is "
        "superseded or resolved; hidden by default"
    ),
]
Visibility = Literal["public", "internal", "private"]
Validity = Literal["valid", "rejected"]


def _text(maximum: str, description: str):
    return Annotated[str, Field(min_length=1, max_length=INPUT_LIMITS[maximum], description=description)]


def _optional_text(maximum: str, description: str):
    return Annotated[str | None, Field(min_length=1, max_length=INPUT_LIMITS[maximum], description=description)]


def _anticipated_errors(function: Callable[..., str]) -> Callable[..., str]:
    """mcp 2 hides the text of crashes; validation and vault failures are expected, so the caller reads them."""

    @functools.wraps(function)
    def guarded(*args: Any, **kwargs: Any) -> str:
        try:
            return function(*args, **kwargs)
        except (ValueError, TypeError, VaultError) as error:
            raise ToolError(str(error)) from error

    return guarded


def create_server(store: Store) -> MCPServer:
    server = MCPServer("agent-mem-vault")
    FilterKind = Annotated[
        Literal[*store.vault.kinds] | None, Field(description="Optional structured memory kind filter")
    ]

    def tool(name: str, description: str):
        register = server.tool(name=name, description=description + ENGLISH, structured_output=False)
        return lambda function: register(_anticipated_errors(function))

    @tool("save_context", "Save free-form context so another MCP-compatible agent can read it later.")
    def save_context(
        agent: _text("agent", "Agent saving the context, for example: claude-code, codex, assistant-a"),
        title: _text("title", "Short descriptive title"),
        content: _text("content", "Full context content"),
        namespace: Namespace = None,
        tags: Tags = None,
    ) -> str:
        record = store.save_context(agent, title, content, namespace, tags)
        return f"Context saved with ID: {record.id}"

    @tool(
        "save_memory",
        "Save structured memory with a kind and optional workflow metadata. The reply lists the active records "
        "on a similar subject, if there are any, so a record that replaces one can be linked with supersedes.",
    )
    def save_memory(
        agent: _text("agent", "Agent saving the memory"),
        kind: Annotated[Kind, Field(description="Structured memory kind")],
        title: _text("title", "Short descriptive title"),
        content: _text("content", "Full memory content"),
        namespace: Namespace = None,
        status: _optional_text(
            "status",
            "Optional status. decision: accepted (default) or superseded; risk: open (default), mitigated or "
            "resolved; other kinds: free text",
        ) = None,
        relatedFiles: Annotated[
            list[Annotated[str, Field(max_length=INPUT_LIMITS["file"])]] | None,
            Field(description="Optional related file paths"),
        ] = None,
        branch: _optional_text("file", "Optional related branch name") = None,
        commit: _optional_text("file", "Optional related commit SHA") = None,
        nextAction: _optional_text("title", "Optional next action") = None,
        tags: Tags = None,
        supersedes: Supersedes = None,
        aliases: Aliases = None,
    ) -> str:
        record = store.save_memory(
            agent,
            kind,
            title,
            content,
            namespace,
            status,
            relatedFiles,
            branch,
            commit,
            nextAction,
            tags,
            supersedes,
            aliases,
        )
        saved = f"Memory saved with ID: {record.id}"
        if similar := store.similar_records(record):
            return f"{saved}\n{SIMILAR_RECORDS}\n{format_records(similar, store.visibility_filter)}"
        return saved

    @tool("read_latest_context", "Read the most recent saved context, optionally filtered by agent.")
    def read_latest_context(
        namespace: Namespace = None, agent: OptionalAgent = None, include_private: IncludePrivate = False
    ) -> str:
        record = store.get_last_context(namespace, agent, include_private)
        if record is None:
            return "No context found."
        return (
            f"**{record.title}** - {record.agent} - {format_timestamp(record.created)} - id {record.short_id}"
            f"\n\n{record.content}"
        )

    @tool("list_contexts", "List recent memory records, newest first.")
    def list_contexts(
        namespace: Namespace = None,
        agent: OptionalAgent = None,
        tags: Tags = None,
        kind: FilterKind = None,
        limit: Annotated[float | None, Field(description="Maximum number of items to list, default: 10")] = None,
        include_private: IncludePrivate = False,
        include_closed: IncludeClosed = False,
    ) -> str:
        records = store.list_contexts(namespace, agent, tags, kind, limit, include_private, include_closed)
        return format_records(records, store.visibility_filter) if records else "No saved context yet."

    @tool(
        "search_memory",
        "Search saved memory by text and filters. When no record of the namespace holds every query word, the reply "
        "lists its closest partial matches and, in a separate section, up to 3 records of other namespaces that "
        "hold every word.",
    )
    def search_memory(
        namespace: Namespace = None,
        query: _optional_text("content", "Optional case-insensitive text query") = None,
        agent: OptionalAgent = None,
        tags: Tags = None,
        kind: FilterKind = None,
        limit: Annotated[
            float | None, Field(description="Maximum number of items to return per section, default: 10")
        ] = None,
        include_private: IncludePrivate = False,
        include_closed: IncludeClosed = False,
    ) -> str:
        filters = (agent, tags, kind, limit, include_private, include_closed)
        records = store.search_memory(namespace, query, *filters)
        if records:
            return format_records(records, store.visibility_filter)
        sections = []
        if query:
            for heading, found in (
                (PARTIAL_MATCHES, store.search_partial(query, namespace, *filters)),
                (ELSEWHERE_MATCHES, store.search_elsewhere(query, namespace, *filters)),
            ):
                if found:
                    sections.append(f"{heading}\n{format_records(found, store.visibility_filter)}")
        return "\n\n".join(sections) or "No matching memory found."

    @tool("create_snapshot", "Save a durable snapshot summary for a namespace.")
    def create_snapshot(
        agent: _text("agent", "Agent creating the snapshot"),
        title: _text("title", "Snapshot title"),
        content: _text("content", "Snapshot summary content"),
        namespace: Namespace = None,
        supersedes: Supersedes = None,
    ) -> str:
        record = store.create_snapshot(agent, title, content, namespace, supersedes)
        return f"Snapshot created with ID: {record.id}"

    @tool(
        "get_project_brief",
        "Read the project brief: the last-session and threads cards, the latest snapshot, the active records "
        "created since it, and a closing 'Consolidation due: <reason>' line when the memory needs consolidating.",
    )
    def get_project_brief(
        namespace: Namespace = None,
        limit: Annotated[
            float | None, Field(description="Maximum number of active records to list, default: 10")
        ] = None,
    ) -> str:
        return format_brief(store.get_project_brief(namespace, limit))

    @tool(
        "update_memory",
        "Update the title, content, tags, aliases, status, visibility or validity of an existing record by ID, "
        "or let it supersede other records. Pass expected_revision to detect changes made since the record was "
        "last read.",
    )
    def update_memory(
        id: RecordId,
        expected_revision: Annotated[
            int | None, Field(ge=1, description="Optional revision last read; a newer revision returns a conflict")
        ] = None,
        title: _optional_text("title", "New title") = None,
        content: _optional_text("content", "New full content") = None,
        tags: Annotated[
            list[Annotated[str, Field(max_length=INPUT_LIMITS["tag"])]] | None,
            Field(max_length=INPUT_LIMITS["tags"], description="New tags replacing all current tags"),
        ] = None,
        status: _optional_text(
            "status", "New status. decision: accepted or superseded; risk: open, mitigated or resolved"
        ) = None,
        visibility: Annotated[Visibility | None, Field(description="New visibility")] = None,
        validity: Annotated[Validity | None, Field(description="New validity; rejected needs rejected_reason")] = None,
        rejected_reason: _optional_text("title", "Why the record is rejected") = None,
        supersedes: Supersedes = None,
        aliases: Aliases = None,
    ) -> str:
        try:
            record = store.update_memory(
                id,
                expected_revision,
                title,
                content,
                tags,
                status,
                visibility,
                validity,
                rejected_reason,
                supersedes,
                aliases,
            )
        except RevisionConflict as conflict:
            return (
                f"Revision conflict: expected revision {conflict.expected} but the current revision is "
                f"{conflict.current}. Read the record again before updating."
            )
        return f"Memory updated. ID: {record.id}. Revision: {record.revision}" if record else "Memory not found."

    @tool(
        "get_memory",
        "Read the full content of records by ID, or by a unique prefix of 8+ characters: the id shown in every list, "
        "search and brief line. Search returns titles only; use this to read the body.",
    )
    def get_memory(
        ids: Annotated[list[RecordId], Field(min_length=1, max_length=INPUT_LIMITS["tags"])],
        include_private: IncludePrivate = False,
    ) -> str:
        return format_memories(ids, store.get_memories(ids, include_private))

    @tool("get_links", "List the outgoing links and the backlinks of a record by ID.")
    def get_links(id: RecordId) -> str:
        found = store.get_links(id)
        return format_links(*found) if found else "Memory not found."

    @tool("list_issues", "List vault files that look like records but cannot be used, with the reason.")
    def list_issues() -> str:
        issues = store.list_issues()
        return format_issues(issues) if issues else "No issues found."

    if RECEIPT_KIND in store.vault.kinds:

        @tool(
            "write_receipt",
            "Record an immutable receipt of finished work with the files and commits it touched.",
        )
        def write_receipt(
            agent: _text("agent", "Agent that did the work"),
            title: _text("title", "Short receipt title"),
            summary: _text("content", "What was done"),
            refs: Annotated[
                list[Annotated[str, Field(max_length=INPUT_LIMITS["file"])]],
                Field(max_length=INPUT_LIMITS["refs"], description="File paths or commit SHAs the work touched"),
            ],
            namespace: Namespace = None,
            harness: _optional_text("agent", "Optional client or harness name, for example: claude-code") = None,
            session: _optional_text("file", "Optional session identifier") = None,
        ) -> str:
            record = store.write_receipt(agent, title, summary, refs, namespace, harness, session)
            return f"Receipt saved with ID: {record.id}"

    if store.companion_max_chars is not None:

        @tool("get_companion", "Read the last-session and threads companion cards of a namespace.")
        def get_companion(namespace: Namespace = None) -> str:
            return format_companion(store.get_companion(namespace))

        @tool(
            "update_companion",
            "Replace the last-session and/or threads companion card of a namespace; each call overwrites the whole "
            "card. last_session: what this session did, what is still unverified, and the next step. threads: one "
            f'line per open work thread, "{THREAD_FORMAT}"; drop the line when the thread is done and pass an empty '
            f"string when no thread is open. Each card is limited to {store.companion_max_chars} characters.",
        )
        def update_companion(
            namespace: Namespace = None,
            last_session: _optional_text(
                "content", "New last-session card: what was done, what is unverified, the next step"
            ) = None,
            threads: Annotated[
                str | None,
                Field(
                    max_length=INPUT_LIMITS["content"],
                    description=f'New threads card, one "{THREAD_FORMAT}" line per open thread; empty for none',
                ),
            ] = None,
        ) -> str:
            store.update_companion(namespace, last_session, threads)
            return "Companion updated."

    return server
