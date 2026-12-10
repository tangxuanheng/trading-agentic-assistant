"""Tool package. Importing it registers every tool in the shared registry."""

from . import market, memory, news, portfolio, rag, trade  # noqa: F401
from .registry import Permission, ToolSpec, get_tool, invoke_tool, list_tools, tool

__all__ = [
    "Permission",
    "ToolSpec",
    "get_tool",
    "invoke_tool",
    "list_tools",
    "tool",
]
