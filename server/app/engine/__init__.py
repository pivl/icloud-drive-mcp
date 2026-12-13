"""iCloud Drive engine.

Vendored from robworks-code/icloud-mcp (MIT License, (c) 2026 Ryan Robson
and Robworks Software LLC). Original repository:
https://github.com/robworks-code/icloud-mcp

Only the engine modules (config, paths, online, local, service) are vendored;
the MCP layer is replaced by this project's own server.py.
"""

from .config import Config, load_config
from .service import DriveService

__all__ = ["Config", "DriveService", "load_config"]
