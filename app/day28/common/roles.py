"""Ma trận quyền công cụ (docs/API-SPEC.md). MỘT nguồn sự thật cho cả 3 MCP server và agent-api;
mỗi lớp vẫn tự kiểm độc lập (agent-api trước khi gọi, MCP server khi nhận)."""
from __future__ import annotations

_ALL = frozenset({"viewer", "analyst", "admin", "research"})
_STAFF = frozenset({"viewer", "analyst", "admin"})
_WRITERS = frozenset({"analyst", "admin"})

TOOL_ROLES: dict[str, frozenset[str]] = {
    # mcp-data
    "describe_dataset": _ALL,
    "read_crm": _STAFF,
    "read_erp": _WRITERS,
    "query_gold": _STAFF,
    "get_lineage": _STAFF,
    # mcp-knowledge
    "search_documents": _ALL,
    "get_document": _ALL,
    # mcp-actions
    "create_credit_request": _WRITERS,
    # agent-api (CP5)
    "run_python": _STAFF,
    "ask_research_agent": _WRITERS,
}


def allowed(tool: str, role: str) -> bool:
    return role in TOOL_ROLES.get(tool, frozenset())
