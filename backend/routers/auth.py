"""backend/routers/auth.py — 认证 / 会话 / 可观测性路由"""
import hmac
import os
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from backend.auth import (
    ALGORITHM,
    create_token,
    get_current_user,
    JWT_KID,
    JWT_PUBLIC_KEY,
    revoke_token,
    TokenResponse,
    UserInfo,
    verify_bearer_token,
)

router = APIRouter()


class LoginRequest(BaseModel):
    """登录请求体（Pydantic model 优于 query params 和 guard clause）"""
    username: str = Field(..., min_length=1, description="用户名")
    password: str = Field(..., min_length=1, description="密码")


@router.post("/api/v1/auth/login", response_model=TokenResponse)
async def login(req: LoginRequest):
    """登录（fail-closed：未配置管理员凭据时禁用登录端点）"""
    ADMIN_USER = os.getenv("ADMIN_USER")
    ADMIN_PASS = os.getenv("ADMIN_PASSWORD")
    if ADMIN_USER is None or ADMIN_PASS is None:
        raise HTTPException(status_code=503, detail="Authentication not configured")
    # 恒定时间比较，避免计时侧信道泄露
    if not hmac.compare_digest(req.username, ADMIN_USER) or not hmac.compare_digest(
        req.password, ADMIN_PASS
    ):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_token(username=req.username, role="admin")
    from backend.auth import ACCESS_TOKEN_EXPIRE_MINUTES
    return TokenResponse(access_token=token, expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60)


@router.post("/api/v1/auth/logout")
async def logout(authorization: Optional[str] = Header(None)):
    """吊销当前令牌（基于 jti 的黑名单，TTL 至原过期时间）。"""
    if not authorization:
        raise HTTPException(status_code=400, detail="Missing Authorization header")
    claims = verify_bearer_token(authorization)
    if not claims:
        raise HTTPException(status_code=401, detail="Invalid token")
    await revoke_token(claims.get("jti"), claims.get("exp"))
    return {"status": "ok"}


@router.get("/api/v1/auth/jwks")
async def jwks():
    """发布公钥（JWKS），供外部服务校验本服务签发的 RS/ES 令牌。"""
    if ALGORITHM.startswith("HS"):
        raise HTTPException(status_code=404, detail="JWKS unavailable for symmetric algorithm")
    if not JWT_PUBLIC_KEY:
        raise HTTPException(status_code=404, detail="Public key not configured")
    from jose import jwk as jose_jwk

    key = jose_jwk.construct(JWT_PUBLIC_KEY, ALGORITHM)
    jwk_dict = key.to_dict()
    jwk_dict.update(kid=JWT_KID, use="sig", alg=ALGORITHM)
    return {"keys": [jwk_dict]}


@router.get("/api/v1/auth/me")
async def get_me(current_user: UserInfo = Depends(get_current_user)):
    if current_user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return current_user


@router.get("/api/v1/system/redis")
async def redis_status(user: UserInfo = Depends(get_current_user)):
    """Redis 健康检查、版本、连接数和命中率（需鉴权；内部异常不向客户端泄露）"""
    try:
        import redis as redis_lib
        r = redis_lib.Redis(
            host=os.environ.get("REDIS_HOST", "redis"),
            port=int(os.environ.get("REDIS_PORT", "6379")),
            db=0,
            password=os.environ.get("REDIS_PASSWORD"),
            socket_connect_timeout=2,
            socket_timeout=2,
            decode_responses=True,
        )
        info = r.info()
        hits = info.get("keyspace_hits", 0)
        misses = info.get("keyspace_misses", 0)
        hit_ratio = round(hits / max(hits + misses, 1) * 100, 1) if (hits + misses) > 0 else None
        return {
            "status": "ok",
            "version": info.get("redis_version", "unknown"),
            "used_memory_human": info.get("used_memory_human", "N/A"),
            "connected_clients": info.get("connected_clients", 0),
            "uptime_seconds": info.get("uptime_in_seconds", 0),
            "keyspace_hit_ratio": hit_ratio,
            "command_stats": {
                "total_commands": info.get("total_commands_processed", 0),
                "ops_per_sec": info.get("instantaneous_ops_per_sec", 0),
            },
        }
    except Exception:
        return {"status": "error", "detail": "redis unavailable"}
