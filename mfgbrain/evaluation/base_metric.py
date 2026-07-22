"""BaseMfgMetric — 制造业评估指标基类

消除重复模式：sentinel、a_measure 代理、is_successful、_clamp、LLM 调用/清理。
支持 rule-based（无需 model）和 LLM-based（需 model）两种子类。
"""

from __future__ import annotations

import json
import logging
import re
from typing import ClassVar, List, Optional

from deepeval.metrics import BaseMetric
from deepeval.metrics.utils import initialize_model
from deepeval.test_case import LLMTestCase
from deepeval.utils import get_or_create_event_loop

from .utils_metric import get_test_case_metadata

logger = logging.getLogger(__name__)


class BaseMfgMetric(BaseMetric):
    """制造业评估指标基类"""

    APPLICABLE_SCENARIOS: ClassVar[set] = set()  # 空=全部适用

    def __init__(self, threshold: float = 0.5, model: Optional[str] = None,
                 async_mode: bool = True, strict_mode: bool = False):
        self.threshold = threshold
        self.async_mode = async_mode
        self.strict_mode = strict_mode
        if model:
            self.model, self.using_native_model = initialize_model(model)
            self.evaluation_model = self.model.get_model_name()
        else:
            self.model = None
            self.using_native_model = False
            self.evaluation_model = "rule-based"

    def _is_applicable(self, test_case: LLMTestCase) -> bool:
        if not self.APPLICABLE_SCENARIOS:
            return True
        meta = get_test_case_metadata(test_case)
        return meta.get("scenario_id", "") in self.APPLICABLE_SCENARIOS

    def measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        if not self._is_applicable(test_case):
            meta = get_test_case_metadata(test_case)
            self.score = -1.0
            self.reason = f"Non-applicable scenario: {meta.get('scenario_id', 'unknown')}"
            self.score_breakdown = {}
            self.success = True
            return -1.0
        return self._evaluate(test_case, *args, **kwargs)

    def _evaluate(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        raise NotImplementedError

    async def a_measure(self, test_case: LLMTestCase, *args, **kwargs) -> float:
        loop = get_or_create_event_loop()
        return await loop.run_in_executor(None, lambda: self.measure(test_case, *args, **kwargs))

    def is_successful(self) -> bool:
        if self.score is None:
            return False
        if self.score < 0:
            return True  # sentinel 不算失败
        return self.score >= self.threshold

    @staticmethod
    def _clamp(value: float, allowed: List[float], tolerance: float = 0.01) -> float:
        return min(allowed, key=lambda a: abs(a - value))

    def _llm_generate(self, prompt: str) -> str:
        raw = self.model.generate(prompt)
        response = raw[0] if isinstance(raw, (tuple, list)) else str(raw)
        return self._clean_llm_response(response)

    @staticmethod
    def _clean_llm_response(text: str) -> str:
        if not text:
            return text
        cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        if not cleaned:
            cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:]).strip()
        return cleaned

    @staticmethod
    def _find_outermost_json(text: str) -> Optional[dict]:
        """用栈匹配找到最外层的 JSON 对象并解析。

        能处理嵌套 JSON（如 claim_review 内的对象数组），
        解决 `\{[^{}]*\}` 正则只匹配扁平 JSON 的问题。
        """
        i = text.find('{')
        if i < 0:
            return None
        depth = 0
        for j in range(i, len(text)):
            if text[j] == '{':
                depth += 1
            elif text[j] == '}':
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[i:j + 1])
                    except json.JSONDecodeError:
                        # 这个区域不合 JSON 法，继续找下一个 { 重新匹配
                        return BaseMfgMetric._find_outermost_json(text[j + 1:])
        return None

    def _parse_json_response(self, response: str) -> Optional[dict]:
        cleaned = self._clean_llm_response(response)
        # 1) 直接解析（最快路径，处理纯 JSON 场景）
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        # 2) 栈匹配外层 JSON（处理带前置文本 + 嵌套 JSON）
        result = self._find_outermost_json(cleaned)
        if result is not None:
            return result
        logger.warning("Failed to parse JSON response: %s", cleaned[:200])
        return None
