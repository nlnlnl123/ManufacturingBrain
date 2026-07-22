"""DeepEval Tracing 适配层

@observe 装饰器已直接应用于 AgentClient.run_case_sync()，
本模块提供 setup_tracing() 用于验证 Tracing 环境。
"""

from .hermes_tracing import setup_tracing

__all__ = ["setup_tracing"]
