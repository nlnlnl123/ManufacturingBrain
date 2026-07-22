"""mcp_server/auth.py — MCP Server Bearer Token 认证"""
from __future__ import annotations

import hmac
import os
from typing import Optional

from backend.auth import verify_bearer_token

API_SECRET_KEY = os.getenv("API_SECRET_KEY", "dev-secret-change-in-production")


class MCPAuthMiddleware:
    @staticmethod
    def authenticate(headers: dict) -> Optional[dict]:
        auth_header = headers.get("authorization", "")
        claims = verify_bearer_token(auth_header)
        if claims:
            return claims
        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer "):]
            if hmac.compare_digest(token, API_SECRET_KEY):
                return {"sub": "api-access", "role": "admin"}
        return None
