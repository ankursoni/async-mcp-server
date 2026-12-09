"""MCP handlers module."""

from fastmcp import FastMCP

from app.handlers.tools import register_tools
from app.providers import Provider

__all__ = ["register_handlers"]


def register_handlers(mcp: FastMCP, providers: list[Provider]) -> None:
    """Register all routes and tools to the MCP server."""
    for provider in providers:
        register_tools(mcp, provider)
