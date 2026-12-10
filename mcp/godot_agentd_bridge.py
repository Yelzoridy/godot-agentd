"""Console entry point: `godot-agentd` starts the MCP stdio bridge.

Kept separate from mcp_bridge.py so the bridge stays importable as a plain file, and so the
installed package never claims the top-level name `mcp` (that belongs to the official SDK).
"""
import sys

from mcp_bridge import main

if __name__ == "__main__":
    sys.exit(main())
