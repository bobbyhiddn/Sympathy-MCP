"""Sympathy-MCP: Remote VM operations as MCP tools.

Sympathetic magic — the connection between puppet and puppeteer.
Agents on masternode puppeteer VMs via structured MCP tools
instead of freeform Bash commands.

Architecture:
  - transport.py — SSH-based command execution and file operations
  - lifecycle.py — Incus VM lifecycle management (snapshot, restore, list, status)
  - config.py   — TOML-based host configuration (~/.config/sympathy-mcp/hosts.toml)
  - server.py   — MCP server entry point (FastMCP + stdio transport)
"""

__version__ = "0.2.0"
