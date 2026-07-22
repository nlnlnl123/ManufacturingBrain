"""LLM-as-Judge 模型配置

提供兼容推理模型（MiMo 等）的 GPTModel 子类和工厂函数。
从 runner.py 拆分而来，职责：LLM 模型创建 + 模板补丁。
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import os
import re
import time
from typing import Optional

from deepeval.models.llms.openai_model import GPTModel

logger = logging.getLogger(__name__)


class ReasoningGPTModel(GPTModel):
    """兼容 MiMo-v2.5-pro 等推理模型的 wrapper。

    推理模型会将思考过程放在 `OldData...OldData` 里，导致 content 为空或混杂非 JSON 内容。
    本 wrapper 在 generate/a_generate 后做后处理：
      1. 优先取 reasoning_content（若 content 为空）
      2. 删除 `OldData...OldData` 标签
      3. 提取最外层 {...} JSON 块，再交给 schema 校验
    """

    _REASONING_TAG = re.compile(r"OldData.*?OldData", re.DOTALL)
    _JSON_CODE_BLOCK = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
    _JSON_BLOCK = re.compile(r"\{.*?\}", re.DOTALL)

    @staticmethod
    def _clean_output(raw: str) -> str:
        if not raw:
            return raw
        cleaned = ReasoningGPTModel._REASONING_TAG.sub("", raw).strip()
        if not cleaned:
            cleaned = raw.strip()
        m = ReasoningGPTModel._JSON_CODE_BLOCK.search(cleaned)
        if m:
            return m.group(1).strip()
        return cleaned

    @staticmethod
    def _extract_balanced_json(text: str) -> Optional[str]:
        start = text.find("{")
        arr_start = text.find("[")
        if arr_start != -1 and (start == -1 or arr_start < start):
            start = arr_start
            opener, closer = "[", "]"
        else:
            opener, closer = "{", "}"
        if start == -1:
            return None

        depth = 0
        in_string = False
        escape = False
        for i, ch in enumerate(text[start:], start):
            if in_string:
                if escape:
                    escape = False
                    continue
                if ch == "\\":
                    escape = True
                    continue
                if ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
                continue
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        return None

    @staticmethod
    def _extract_json_object(text: str) -> str:
        balanced = ReasoningGPTModel._extract_balanced_json(text)
        if balanced:
            return balanced
        m = ReasoningGPTModel._JSON_BLOCK.search(text)
        return m.group(0) if m else text

    @staticmethod
    def _repair_json_text(text: str) -> str:
        text = text.strip()
        try:
            _json.loads(text)
            return text
        except Exception:
            pass

        m = ReasoningGPTModel._JSON_CODE_BLOCK.search(text)
        if m:
            text = m.group(1).strip()
            try:
                _json.loads(text)
                return text
            except Exception:
                pass

        candidate = text.replace("'", '"')
        try:
            _json.loads(candidate)
            return candidate
        except Exception:
            pass

        def _quote_keys(s: str) -> str:
            return re.sub(
                r'([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)', r'\1"\2"\3', s
            )

        candidate = _quote_keys(text)
        try:
            _json.loads(candidate)
            return candidate
        except Exception:
            pass

        candidate = re.sub(r",(\s*[}\]])", r"\1", text)
        try:
            _json.loads(candidate)
            return candidate
        except Exception:
            pass

        candidate = _quote_keys(text.replace("'", '"'))
        candidate = re.sub(r",(\s*[}\]])", r"\1", candidate)
        try:
            _json.loads(candidate)
            return candidate
        except Exception:
            pass

        return text

    @staticmethod
    def _postprocess(raw: Optional[str], completion) -> str:
        content = raw or ""
        cleaned = ReasoningGPTModel._clean_output(content)
        if cleaned:
            return cleaned

        try:
            reasoning = getattr(completion.choices[0].message, "reasoning_content", None) or ""
        except Exception:
            reasoning = ""
        if not reasoning:
            return ""
        m = ReasoningGPTModel._JSON_BLOCK.search(reasoning)
        if m:
            return m.group(0)
        return ""

    def _client_kwargs(self):
        kwargs = super()._client_kwargs()
        if not kwargs.get("timeout") or kwargs["timeout"] < 180:
            kwargs["timeout"] = 180.0
        return kwargs

    @staticmethod
    def _should_retry(exc: Exception) -> bool:
        import openai
        from deepeval.errors import DeepEvalError

        retry_types = (
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.RateLimitError,
            openai.InternalServerError,
        )
        if isinstance(exc, retry_types):
            return True
        if isinstance(exc, DeepEvalError):
            return True
        exc_str = str(exc).lower()
        if any(k in exc_str for k in ("json", "invalid", "schema", "validation")):
            return True
        return False

    def _parse_schema_output(self, raw: str, schema):
        from deepeval.models.llms.utils import trim_and_load_json

        cleaned = self._clean_output(raw)
        extracted = self._extract_json_object(cleaned)
        try:
            return schema.model_validate(trim_and_load_json(extracted))
        except Exception:
            repaired = self._repair_json_text(extracted)
            try:
                return schema.model_validate(trim_and_load_json(repaired))
            except Exception:
                repaired_whole = self._repair_json_text(cleaned)
                return schema.model_validate(trim_and_load_json(repaired_whole))

    def _do_generate_sync(self, client, messages, schema=None):
        if schema and self.supports_structured_outputs() is True:
            completion = client.beta.chat.completions.parse(
                model=self.name,
                messages=messages,
                response_format=schema,
                temperature=self.temperature,
                **self.generation_kwargs,
            )
            parsed = completion.choices[0].message.parsed
            cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
            self._update_llm_span_from_completion(completion, messages)
            if parsed is not None:
                return parsed, cost, completion
            raw = self._postprocess(completion.choices[0].message.content, completion)
            return self._parse_schema_output(raw, schema), cost, completion

        if schema and self.supports_json_mode() is True:
            completion = client.beta.chat.completions.parse(
                model=self.name,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=self.temperature,
                **self.generation_kwargs,
            )
            raw = self._postprocess(completion.choices[0].message.content, completion)
            cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
            self._update_llm_span_from_completion(completion, messages)
            return self._parse_schema_output(raw, schema), cost, completion

        completion = client.chat.completions.create(
            model=self.name,
            messages=messages,
            temperature=self.temperature,
            **self.generation_kwargs,
        )
        raw = self._postprocess(completion.choices[0].message.content, completion)
        cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
        self._update_llm_span_from_completion(completion, messages)
        if schema:
            return self._parse_schema_output(raw, schema), cost, completion
        return raw, cost, completion

    async def _do_generate_async(self, client, messages, schema=None):
        if schema and self.supports_structured_outputs() is True:
            completion = await client.beta.chat.completions.parse(
                model=self.name,
                messages=messages,
                response_format=schema,
                temperature=self.temperature,
                **self.generation_kwargs,
            )
            parsed = completion.choices[0].message.parsed
            cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
            self._update_llm_span_from_completion(completion, messages)
            if parsed is not None:
                return parsed, cost, completion
            raw = self._postprocess(completion.choices[0].message.content, completion)
            return self._parse_schema_output(raw, schema), cost, completion

        if schema and self.supports_json_mode() is True:
            completion = await client.beta.chat.completions.parse(
                model=self.name,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=self.temperature,
                **self.generation_kwargs,
            )
            raw = self._postprocess(completion.choices[0].message.content, completion)
            cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
            self._update_llm_span_from_completion(completion, messages)
            return self._parse_schema_output(raw, schema), cost, completion

        completion = await client.chat.completions.create(
            model=self.name,
            messages=messages,
            temperature=self.temperature,
            **self.generation_kwargs,
        )
        raw = self._postprocess(completion.choices[0].message.content, completion)
        cost = self.calculate_cost(completion.usage.prompt_tokens, completion.usage.completion_tokens)
        self._update_llm_span_from_completion(completion, messages)
        if schema:
            return self._parse_schema_output(raw, schema), cost, completion
        return raw, cost, completion

    def generate(self, prompt, schema=None):
        client = self.load_model(async_mode=False)
        content = [{"type": "text", "text": prompt}]
        messages = [{"role": "user", "content": content}]

        max_retries = 3
        base_delay = 1.0
        last_exc = None
        for attempt in range(max_retries):
            try:
                result, cost, _ = self._do_generate_sync(client, messages, schema=schema)
                return result, cost
            except Exception as exc:
                last_exc = exc
                if not self._should_retry(exc) or attempt == max_retries - 1:
                    raise
                delay = base_delay * (2 ** attempt)
                logger.warning("ReasoningGPTModel sync 调用失败（%d/%d）: %s，%ss 后重试", attempt + 1, max_retries, exc, delay)
                time.sleep(delay)
        raise last_exc

    async def a_generate(self, prompt, schema=None):
        client = self.load_model(async_mode=True)
        content = [{"type": "text", "text": prompt}]
        messages = [{"role": "user", "content": content}]

        max_retries = 3
        base_delay = 1.0
        last_exc = None
        for attempt in range(max_retries):
            try:
                result, cost, _ = await self._do_generate_async(client, messages, schema=schema)
                return result, cost
            except Exception as exc:
                last_exc = exc
                if not self._should_retry(exc) or attempt == max_retries - 1:
                    raise
                delay = base_delay * (2 ** attempt)
                logger.warning("ReasoningGPTModel async 调用失败（%d/%d）: %s，%ss 后重试", attempt + 1, max_retries, exc, delay)
                await asyncio.sleep(delay)
        raise last_exc


def create_judge_model() -> GPTModel:
    """创建 LLM-as-Judge 模型实例。

    优先级：环境变量 JUDGE_API_KEY > OPENAI_API_KEY > MIMO_API_KEY。
    单一秘钥模式，不再使用 KeyRotator 多秘钥轮转。
    """
    model_name = os.environ.get("JUDGE_MODEL_NAME") or os.environ.get("OPENAI_MODEL_NAME", "deepseek-v4-flash")
    base_url = os.environ.get("JUDGE_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com/v1")

    api_key = (
        os.environ.get("JUDGE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("MIMO_API_KEY")
    )
    if not api_key:
        logger.warning("未配置 JUDGE_API_KEY、OPENAI_API_KEY 或 MIMO_API_KEY，LLM-as-Judge 可能无法工作")

    if model_name and "mimo" in model_name.lower():
        return ReasoningGPTModel(
            model=model_name,
            base_url=base_url,
            api_key=api_key,
            generation_kwargs={"max_tokens": 8192},
        )
    return GPTModel(
        model=model_name,
        base_url=base_url,
        api_key=api_key,
    )


def patch_task_completion_template():
    """修复 DeepEval 4.0.7 TaskCompletionMetric 模板变量名不匹配 bug。

    模板 extract_goal_and_outcome.txt 使用 {{ tools_called_formatted }}，
    但 metric 传入的 kwarg 名是 tools_called（List[ToolCall]），导致 Jinja2 UndefinedError。
    """
    from deepeval.metrics.task_completion.task_completion import TaskCompletionMetric

    def _format_tools_called(tools):
        if not tools:
            return "No tools called."
        parts = []
        for tc in tools:
            name = getattr(tc, "name", str(tc))
            params = getattr(tc, "input_parameters", {})
            parts.append(_json.dumps({"name": name, "input_parameters": params}, ensure_ascii=False, default=str))
        return "[\n" + ",\n".join(parts) + "\n]"

    _orig_async = TaskCompletionMetric._a_extract_task_and_outcome
    _orig_sync = TaskCompletionMetric._extract_task_and_outcome

    async def _patched_async(self, test_case):
        has_trace = isinstance(test_case._trace_dict, dict)
        if not has_trace:
            prompt = self._get_prompt(
                "extract_goal_and_outcome",
                input=test_case.input,
                actual_output=test_case.actual_output,
                tools_called_formatted=_format_tools_called(test_case.tools_called),
            )
            from deepeval.metrics.task_completion.task_completion import TaskAndOutcome, a_generate_with_schema_and_extract
            return await a_generate_with_schema_and_extract(
                metric=self,
                prompt=prompt,
                schema_cls=TaskAndOutcome,
                extract_schema=lambda s: (s.task, s.outcome),
                extract_json=lambda data: (data["task"], data["outcome"]),
            )
        return await _orig_async(self, test_case)

    def _patched_sync(self, test_case):
        has_trace = isinstance(test_case._trace_dict, dict)
        if not has_trace:
            prompt = self._get_prompt(
                "extract_goal_and_outcome",
                input=test_case.input,
                actual_output=test_case.actual_output,
                tools_called_formatted=_format_tools_called(test_case.tools_called),
            )
            from deepeval.metrics.task_completion.task_completion import TaskAndOutcome, generate_with_schema_and_extract
            return generate_with_schema_and_extract(
                metric=self,
                prompt=prompt,
                schema_cls=TaskAndOutcome,
                extract_schema=lambda s: (s.task, s.outcome),
                extract_json=lambda data: (data["task"], data["outcome"]),
            )
        return _orig_sync(self, test_case)

    TaskCompletionMetric._a_extract_task_and_outcome = _patched_async
    TaskCompletionMetric._extract_task_and_outcome = _patched_sync
