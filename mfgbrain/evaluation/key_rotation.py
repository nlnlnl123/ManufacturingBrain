"""API 秘钥轮转 — 多秘钥自动切换，避免 402 中断评测

从 .env 文件或环境变量读取逗号分隔的多个 API key，
当某个 key 遇到 402（余额不足）时自动切换到下一个。

配置方式：
  .env 文件：
    JUDGE_API_KEYS=sk-aaa,sk-bbb,sk-ccc
    HERMES_API_KEYS=sk-xxx,sk-yyy

  或环境变量（优先级更高）：
    export JUDGE_API_KEYS=sk-aaa,sk-bbb

  向后兼容：如果没有 JUDGE_API_KEYS，回退读取 JUDGE_API_KEY。
"""

from __future__ import annotations

import logging
import os
from typing import List, Optional

logger = logging.getLogger(__name__)


def _load_keys_from_env(prefix: str) -> List[str]:
    """从环境变量/.env 读取秘钥列表

    查找顺序：
    1. {prefix}S=sk1,sk2,sk3（复数，逗号分隔）
    2. {prefix}=sk1（单数，向后兼容）

    Returns:
        非空秘钥列表
    """
    # 尝试 dotenv 加载（不强制，没有 .env 也不报错）
    try:
        from dotenv import load_dotenv
        load_dotenv(override=False)
    except ImportError:
        pass

    # 1. 复数形式
    keys_str = os.environ.get(f"{prefix}S", "")
    if keys_str:
        keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        if keys:
            logger.info("从 %sS 读取到 %d 个秘钥", prefix, len(keys))
            return keys

    # 2. 单数形式（向后兼容）
    single_key = os.environ.get(prefix, "")
    if single_key and single_key.strip():
        logger.info("从 %s 读取到 1 个秘钥（单数模式）", prefix)
        return [single_key.strip()]

    return []


class KeyRotator:
    """API 秘钥轮转器

    用法：
        rotator = KeyRotator("JUDGE_API_KEY")
        api_key = rotator.current()  # 获取当前秘钥
        rotator.mark_402()           # 标记当前秘钥 402，自动切换
    """

    def __init__(self, env_prefix: str = "JUDGE_API_KEY"):
        self._keys = _load_keys_from_env(env_prefix)
        self._index = 0
        self._exhausted = False
        if not self._keys:
            logger.warning("KeyRotator(%s): 未找到任何秘钥", env_prefix)

    @property
    def available_count(self) -> int:
        return len(self._keys)

    def current(self) -> Optional[str]:
        """获取当前活跃秘钥"""
        if not self._keys:
            return None
        if self._index >= len(self._keys):
            self._exhausted = True
            return self._keys[-1]  # 兜底返回最后一个
        return self._keys[self._index]

    def mark_402(self) -> bool:
        """标记当前秘钥遇到 402，切换到下一个。

        Returns:
            True 表示切换成功（还有备用秘钥），False 表示已耗尽
        """
        if not self._keys or self._index >= len(self._keys) - 1:
            self._exhausted = True
            logger.warning("KeyRotator: 所有秘钥已耗尽（%d 个），无法继续轮转", len(self._keys))
            return False

        old_index = self._index
        self._index += 1
        logger.info(
            "KeyRotator: 秘钥 #%d → #%d（共 %d 个），402 自动切换",
            old_index + 1, self._index + 1, len(self._keys),
        )
        return True

    @property
    def is_exhausted(self) -> bool:
        return self._exhausted

    def reset(self) -> None:
        """重置到第一个秘钥"""
        self._index = 0
        self._exhausted = False


# ── 全局实例（延迟初始化）─────────────────────────────────────

_judge_rotator: Optional[KeyRotator] = None
_hermes_rotator: Optional[KeyRotator] = None
_mimo_rotator: Optional[KeyRotator] = None


def _get_rotator_with_fallback(primary_prefix: str, fallback_prefixes: List[str]) -> KeyRotator:
    """获取指定前缀的轮转器，未找到时按 fallback 前缀依次尝试。"""
    rotator = KeyRotator(primary_prefix)
    for fallback in fallback_prefixes:
        if rotator.available_count > 0:
            break
        rotator = KeyRotator(fallback)
    return rotator


def get_judge_rotator() -> KeyRotator:
    """获取 Judge 秘钥轮转器（单例）

    优先使用 JUDGE_API_KEY(S)；未配置时回退到 MIMO_API_KEY(S) / OPENAI_API_KEY，
    实现与 Agent 模型的统一密钥源。
    """
    global _judge_rotator
    if _judge_rotator is None:
        _judge_rotator = _get_rotator_with_fallback(
            "JUDGE_API_KEY",
            ["MIMO_API_KEY", "OPENAI_API_KEY"],
        )
    return _judge_rotator


def get_mimo_rotator() -> KeyRotator:
    """获取 MiMo / OpenAI 兼容秘钥轮转器（单例）

    优先使用 MIMO_API_KEYS（逗号分隔），未配置时回退到 MIMO_API_KEY。
    """
    global _mimo_rotator
    if _mimo_rotator is None:
        _mimo_rotator = _get_rotator_with_fallback(
            "MIMO_API_KEY",
            ["OPENAI_API_KEY"],
        )
    return _mimo_rotator


def get_hermes_rotator() -> KeyRotator:
    """获取 Hermes 秘钥轮转器（单例）"""
    global _hermes_rotator
    if _hermes_rotator is None:
        _hermes_rotator = KeyRotator("HERMES_API_KEY")
    return _hermes_rotator
