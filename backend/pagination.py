"""backend/pagination.py — 统一分页响应模型和工具函数"""
from typing import Generic, TypeVar, List
from pydantic import BaseModel

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    """通用分页响应模型"""
    items: List[T]
    total: int
    offset: int
    limit: int
    has_more: bool

    @classmethod
    def from_list(cls, items: List[T], total: int, offset: int, limit: int) -> "PaginatedResponse[T]":
        return cls(
            items=items,
            total=total,
            offset=offset,
            limit=limit,
            has_more=(offset + limit) < total,
        )


def parse_pagination(offset: int = 0, limit: int = 50, max_limit: int = 500) -> tuple[int, int]:
    """解析并限制分页参数"""
    return max(offset, 0), min(max(limit, 1), max_limit)
