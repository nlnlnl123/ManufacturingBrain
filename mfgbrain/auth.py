"""mfgbrain/auth.py — MfgBrain 认证工具（共用 backend.auth）

MfgBrain 的所有HTTP端点复用 backend 的JWT鉴权机制。
本模块仅做统一再导出，避免各业务文件重复 import。
"""
from backend.auth import (
    get_current_user,
    require_user,
    UserInfo,
    verify_service_token,
    verify_service_token_raw,
    create_service_token,
)

__all__ = [
    "get_current_user",
    "require_user",
    "UserInfo",
    "verify_service_token",
    "verify_service_token_raw",
    "create_service_token",
]
