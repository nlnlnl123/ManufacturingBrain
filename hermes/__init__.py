"""Hermes Web Adapter — 制造业智能决策助手 Web 代理层

架构:
    HTTP Client → Web Adapter (hermes/web_adapter.py)
                     → Hermes Agent CLI (hermes/hermes_bridge.py)
                         → MCP Server (mcp_server/)
                             → SCADA / MES / ERP / MfgBrain

本模块提供：
- web_adapter: FastAPI 应用 (OpenAI 兼容 API)
- hermes_bridge: Hermes Agent 进程通信桥
- streaming: SSE 流式输出 (legacy, 已集成到 web_adapter)

启动:
    uvicorn hermes.app:app --host 0.0.0.0 --port 8650
"""

__version__ = "0.2.0"

__all__ = [
    "web_adapter",
    "hermes_bridge",
]
