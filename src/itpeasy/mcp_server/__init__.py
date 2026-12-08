"""Zero-dependency MCP server (JSON-RPC 2.0 over stdio and Streamable HTTP)."""

from .server import MCPDispatcher, run_stdio_mcp_server

__all__ = ["MCPDispatcher", "run_stdio_mcp_server"]
