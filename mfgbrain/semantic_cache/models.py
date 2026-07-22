"""语义缓存数据模型"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional


@dataclass
class CachedAnswer:
    id: int
    question: str
    answer: str
    equipment_id: Optional[str]
    scenario: Optional[str]
    similarity: float
    hit_count: int
    created_at: datetime
    expires_at: Optional[datetime]


@dataclass
class CachedToolResult:
    id: int
    tool_name: str
    params: Dict[str, Any]
    result: Dict[str, Any]
    similarity: float
    hit_count: int
    created_at: datetime
    expires_at: Optional[datetime]
