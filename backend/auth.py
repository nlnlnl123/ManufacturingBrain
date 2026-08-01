"""backend/auth.py — JWT 认证工具模块"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import redis.asyncio as aioredis
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from pydantic import BaseModel

load_dotenv()

logger = logging.getLogger(__name__)

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    # 未配置时使用一次性随机密钥：避免在代码库中存在可被猜解的默认密钥；
    # 代价是重启后已签发 token 失效（开发可接受，生产务必通过环境变量设置强密钥）。
    import secrets as _secrets

    JWT_SECRET = _secrets.token_hex(32)
    logger.warning(
        "JWT_SECRET 未配置，已生成一次性随机密钥；生产环境请通过环境变量设置强密钥"
    )
# 签名算法：默认 HS256（对称，单签发方/单校验方内部场景足够安全）；
# 配置为 RS256/ES256 可启用非对称签名（便于密钥轮换、防密钥泄露即全局沦陷）。
ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256").upper()
JWT_KID = os.getenv("JWT_KID", "mes-default")
JWT_PRIVATE_KEY = os.getenv("JWT_PRIVATE_KEY")
JWT_PUBLIC_KEY = os.getenv("JWT_PUBLIC_KEY")
if ALGORITHM.startswith(("RS", "ES", "PS")) and (not JWT_PRIVATE_KEY or not JWT_PUBLIC_KEY):
    raise RuntimeError(
        f"JWT_ALGORITHM={ALGORITHM} 需同时配置 JWT_PRIVATE_KEY / JWT_PUBLIC_KEY（PEM 格式）"
    )
# 访问令牌默认有效期：JWT 安全最佳实践建议访问令牌尽量短（≤15min），
# 这里取 30min 兼顾内部看板体验；可通过 JWT_EXPIRE_MINUTES 调整，并建议配套刷新令牌。
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "30"))
JWT_ISSUER = os.getenv("JWT_ISSUER", "mes-backend")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE", "mes-api")
REDIS_URL = os.getenv(
    "JWT_REVOCATION_REDIS_URL",
    f"redis://{os.getenv('REDIS_HOST', 'localhost')}:{os.getenv('REDIS_PORT', '6379')}/{os.getenv('REDIS_DB', '0')}",
)


def _signing_key():
    """签发所用密钥：对称算法用 JWT_SECRET，非对称用私钥 PEM"""
    return JWT_SECRET if ALGORITHM.startswith("HS") else JWT_PRIVATE_KEY


def _verification_key():
    """校验所用密钥：对称算法用 JWT_SECRET，非对称用公钥 PEM"""
    return JWT_SECRET if ALGORITHM.startswith("HS") else JWT_PUBLIC_KEY


# ---- 令牌吊销（基于 jti 的 Redis 黑名单）----
_rev_redis = None


def _get_rev_redis():
    global _rev_redis
    if _rev_redis is None:
        _rev_redis = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _rev_redis


async def revoke_token(jti: str, exp: Optional[int] = None):
    """将 jti 加入黑名单，TTL 设为令牌剩余有效期（过期后自动清理）"""
    if not jti:
        return
    now = int(datetime.now(timezone.utc).timestamp())
    ttl = max((exp or now + 86400) - now, 1)
    try:
        r = _get_rev_redis()
        await r.set(f"jwt:revoked:{jti}", "1", ex=ttl)
    except Exception as e:  # 吊销存储不可用时记录但不阻断登出
        logger.warning("revoke_token failed: %s", e)


async def is_token_revoked(jti: str) -> bool:
    if not jti:
        return False
    try:
        r = _get_rev_redis()
        return bool(await r.exists(f"jwt:revoked:{jti}"))
    except Exception as e:
        # 吊销存储不可用时 fail-open（避免 Redis 故障导致全员无法访问），
        # 仍依赖 exp 过期兜底。
        logger.warning("is_token_revoked check failed (fail-open): %s", e)
        return False

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserInfo(BaseModel):
    username: str
    role: str = "viewer"


def create_token(username: str, expires_delta: Optional[timedelta] = None, role: str = "viewer") -> str:
    if expires_delta is None:
        expires_delta = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    now = datetime.now(timezone.utc)
    to_encode = {
        "sub": username,
        "iat": now,
        "exp": now + expires_delta,
        "role": role,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(
        to_encode, _signing_key(), algorithm=ALGORITHM, headers={"kid": JWT_KID}
    )


def verify_token(token: str) -> dict:
    # 白名单算法 + 校验签发方/受众，防止 alg:none / 算法混淆 / 错误签发方攻击
    return jwt.decode(
        token,
        _verification_key(),
        algorithms=[ALGORITHM],
        issuer=JWT_ISSUER,
        audience=JWT_AUDIENCE,
    )


async def get_current_user(token: str = Depends(oauth2_scheme)) -> UserInfo:
    # 开发模式：无 token 时返回默认用户，避免前端 401
    if token is None:
        if os.getenv("AUTH_DEV_BYPASS", "true").lower() in ("true", "1", "yes"):
            return UserInfo(username="dev_user", role="admin")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = verify_token(token)
        # 吊销检查（基于 jti 黑名单）
        jti = claims.get("jti")
        if jti and await is_token_revoked(jti):
            raise JWTError("token revoked")
        username = claims.get("sub")
        role = claims.get("role", "viewer")
        if username:
            return UserInfo(username=username, role=role)
    except JWTError:
        pass
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_user(current_user: Optional[UserInfo] = Depends(get_current_user)) -> UserInfo:
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current_user


def verify_bearer_token(token_string: str) -> Optional[dict]:
    if not token_string or not token_string.startswith("Bearer "):
        return None
    token = token_string[len("Bearer "):]
    try:
        return jwt.decode(
            token,
            _verification_key(),
            algorithms=[ALGORITHM],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
        )
    except JWTError:
        return None


async def verify_bearer_token_async(token_string: str) -> Optional[dict]:
    """异步版本：额外执行吊销检查，供 WebSocket 鉴权使用"""
    claims = verify_bearer_token(token_string)
    if not claims:
        return None
    jti = claims.get("jti")
    if jti and await is_token_revoked(jti):
        return None
    return claims


# ---------------------------------------------------------------------------
# 服务间认证（service-to-service，防内部端点裸奔）
# ---------------------------------------------------------------------------
# 内部服务（如 mfgbrain 调用 backend 的 /internal/sync-incident-to-graph）
# 通过共享服务密钥签发的 JWT 校验身份，避免无鉴权暴露写接口。
# 调用方应在请求头携带 `Authorization: Bearer <token>` 或 `X-Service-Token: <token>`，
# 其中 token 用与 backend 相同的 JWT_SECRET/ALGORITHM 签发，且 claim 含 `svc=true`。
import base64 as _base64

_SERVICE_SCOPE = os.getenv("SERVICE_TOKEN_SCOPE", "internal")


def create_service_token(scope: str = None) -> str:
    """为内部服务签发 service-to-service 令牌（role=service，svc=true）"""
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "service-account",
            "iat": now,
            "exp": now + timedelta(days=365),
            "role": "service",
            "svc": True,
            "scope": scope or _SERVICE_SCOPE,
            "iss": JWT_ISSUER,
            "aud": JWT_AUDIENCE,
            "j!,i": uuid.uuid4().hex,
        },
        _signing_key(),
        algorithm=ALGORITHM,
        headers={"kid": JWT_KID},
    )


def verify_service_token_raw(token: str) -> Optional[dict]:
    """校验服务令牌，要求 claim 含 svc=true 且算法/签发方/受众匹配。"""
    try:
        claims = jwt.decode(
            token,
            _verification_key(),
            algorithms=[ALGORITHM],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
        )
    except JWTError:
        return None
    if not claims.get("svc"):
        return None
    return claims


async def verify_service_token(token_string: str) -> Optional[dict]:
    """异步校验（含吊销检查），供路由依赖使用。"""
    claims = verify_service_token_raw(token_string)
    if not claims:
        return None
    jti = claims.get("jti")
    if jti and await is_token_revoked(jti):
        return None
    return claims
