"""mock_gen 内部工具函数

集中放置 JSON 序列化、全局 ID 计数器、序列化辅助等通用能力，
避免在多个生成器里重复实现。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, List


# ---------------------------------------------------------------------------
# JSON 序列化
# ---------------------------------------------------------------------------

class DateTimeEncoder(json.JSONEncoder):
    """统一处理 datetime / 带 model_dump 的 Pydantic v2 对象"""

    def default(self, obj: Any) -> Any:
        if isinstance(obj, datetime):
            return obj.isoformat()
        return super().default(obj)


def to_dict(obj: Any) -> Any:
    """Pydantic v2 对象 -> dict，其它对象 -> __dict__"""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return obj


def dump_jsonl(records: Iterable[Any], filepath: str | Path) -> int:
    """流式写入 JSON Lines（每行一个对象），避免一次性全量加载到内存"""
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            json.dump(to_dict(r), f, cls=DateTimeEncoder, ensure_ascii=False)
            f.write("\n")
            count += 1
    return count


def dump_json_array(records: List[Any], filepath: str | Path) -> int:
    """整数组形式写 JSON（用于 DB seed 场景，保留完整结构）"""
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [to_dict(r) for r in records]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, cls=DateTimeEncoder, ensure_ascii=False, indent=2)
    return len(payload)


# ---------------------------------------------------------------------------
# 全局 ID 计数器（线程安全）
# ---------------------------------------------------------------------------

_counter_lock = threading.Lock()
_counters: dict[str, int] = {}


def next_id(prefix: str, date_obj: datetime | None = None, width: int = 4) -> str:
    """生成全局递增的序号 ID：{prefix}-{YYYYMMDD}-{NNNN}

    与实例级 _counter 不同，本计数器跨实例共享，保证同日多次实例化不撞号。
    """
    if date_obj is None:
        date_obj = datetime.now(timezone.utc)
    key = f"{prefix}:{date_obj.strftime('%Y%m%d')}"
    with _counter_lock:
        _counters[key] = _counters.get(key, 0) + 1
        return f"{prefix}-{date_obj.strftime('%Y%m%d')}-{_counters[key]:0{width}d}"


def reset_counters() -> None:
    """测试用：重置全局计数器"""
    with _counter_lock:
        _counters.clear()


# ---------------------------------------------------------------------------
# 路径辅助
# ---------------------------------------------------------------------------

def project_root() -> Path:
    """返回项目根目录（mock_gen/_utils.py 的祖父级 = 项目根）"""
    return Path(__file__).resolve().parent.parent


__all__ = [
    "DateTimeEncoder",
    "to_dict",
    "dump_jsonl",
    "dump_json_array",
    "next_id",
    "reset_counters",
    "project_root",
]
