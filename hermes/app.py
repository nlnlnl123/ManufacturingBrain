"""Hermes Web Adapter — 入口点

这是 Hermes Agent Web 代理层的精简入口。
真正的 Hermes Agent 运行时通过 hermes_bridge.py 对接。

架构:
    HTTP Client → Web Adapter (本文件)
                     → Hermes Agent CLI (hermes_bridge.py)
                         → MCP Server (制造业工具, mcp_server/)

启动:
    # 方式1: 直接运行
    uvicorn hermes.app:app --host 0.0.0.0 --port 8650

    # 方式2: 通过 web_adapter
    uvicorn hermes.web_adapter:app --host 0.0.0.0 --port 8650

    # 方式3: Python 入口
    python -m hermes.app
"""

from __future__ import annotations

# 直接从 web_adapter 导入应用实例
from .web_adapter import app, create_app

__all__ = ["app", "create_app"]


def main():
    """命令行入口"""
    import uvicorn
    import os

    host = os.environ.get("HERMES_WEB_HOST", "0.0.0.0")
    port = int(os.environ.get("HERMES_WEB_PORT", "8642"))

    print(f"Hermes Web Adapter starting on {host}:{port}")
    print(f"  API docs:  http://localhost:{port}/docs")
    print(f"  Health:    http://localhost:{port}/health")
    print()

    uvicorn.run(
        "hermes.web_adapter:app",
        host=host,
        port=port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
