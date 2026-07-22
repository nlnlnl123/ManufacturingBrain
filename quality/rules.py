"""数据质量校验 - 规则引擎

支持声明式规则定义和灵活的执行策略：
- 内置规则：必填、范围、唯一性、正则、枚举、跨字段
- 自定义规则：用户传入 callable
- 执行策略：all_pass / any_pass / weighted_score
- 失败处理：raise / log / quarantine
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Union

logger = logging.getLogger(__name__)


class RuleSeverity(str, Enum):
    """规则严重程度"""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class RuleStrategy(str, Enum):
    """校验执行策略"""
    ALL_PASS = "all_pass"        # 所有规则必须通过
    ANY_PASS = "any_pass"        # 任一规则通过
    WEIGHTED = "weighted"        # 加权评分


@dataclass
class RuleResult:
    """单条规则的执行结果"""
    rule_name: str
    passed: bool
    severity: RuleSeverity
    message: str = ""
    actual_value: Any = None
    expected: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_name": self.rule_name,
            "passed": self.passed,
            "severity": self.severity.value,
            "message": self.message,
            "actual_value": self.actual_value,
            "expected": self.expected,
        }


@dataclass
class QualityReport:
    """数据质量检查报告"""
    check_name: str
    dataset_name: str
    checked_at: datetime = field(default_factory=datetime.utcnow)
    total_rules: int = 0
    passed_rules: int = 0
    failed_rules: int = 0
    score: float = 100.0  # 0-100
    results: List[RuleResult] = field(default_factory=list)
    status: str = "pass"  # pass / warn / fail

    def add_result(self, result: RuleResult) -> None:
        self.results.append(result)
        self.total_rules += 1
        if result.passed:
            self.passed_rules += 1
        else:
            self.failed_rules += 1
        self._update_status()

    def _update_status(self) -> None:
        has_critical = any(
            not r.passed and r.severity == RuleSeverity.CRITICAL for r in self.results
        )
        has_error = any(
            not r.passed and r.severity == RuleSeverity.ERROR for r in self.results
        )
        has_warning = any(
            not r.passed and r.severity == RuleSeverity.WARNING for r in self.results
        )
        if has_critical:
            self.status = "fail"
        elif has_error:
            self.status = "fail"
        elif has_warning:
            self.status = "warn"
        else:
            self.status = "pass"
        self.score = round(100 * self.passed_rules / max(self.total_rules, 1), 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "dataset_name": self.dataset_name,
            "checked_at": self.checked_at.isoformat(),
            "total_rules": self.total_rules,
            "passed_rules": self.passed_rules,
            "failed_rules": self.failed_rules,
            "score": self.score,
            "status": self.status,
            "results": [r.to_dict() for r in self.results],
        }


# ---------------------------------------------------------------------------
# 规则基类
# ---------------------------------------------------------------------------

class QualityRule(ABC):
    """质量规则抽象基类"""

    def __init__(
        self,
        name: str,
        field_name: str,
        severity: RuleSeverity = RuleSeverity.ERROR,
        description: str = "",
    ):
        self.name = name
        self.field_name = field_name
        self.severity = severity
        self.description = description

    @abstractmethod
    def check(self, record: Dict[str, Any]) -> RuleResult:
        """对单条记录执行规则，返回结果"""
        pass


# ---------------------------------------------------------------------------
# 内置规则
# ---------------------------------------------------------------------------

class NotNullRule(QualityRule):
    """非空校验"""

    def __init__(self, field_name: str, severity: RuleSeverity = RuleSeverity.ERROR):
        super().__init__(f"not_null_{field_name}", field_name, severity)

    def check(self, record: Dict[str, Any]) -> RuleResult:
        value = record.get(self.field_name)
        passed = value is not None and value != ""
        return RuleResult(
            rule_name=self.name,
            passed=passed,
            severity=self.severity,
            message=f"Field '{self.field_name}' must not be null/empty",
            actual_value=value,
        )


class RangeRule(QualityRule):
    """数值范围校验"""

    def __init__(
        self,
        field_name: str,
        min_value: Optional[float] = None,
        max_value: Optional[float] = None,
        inclusive: bool = True,
        severity: RuleSeverity = RuleSeverity.ERROR,
    ):
        super().__init__(f"range_{field_name}", field_name, severity)
        self.min_value = min_value
        self.max_value = max_value
        self.inclusive = inclusive

    def check(self, record: Dict[str, Any]) -> RuleResult:
        value = record.get(self.field_name)
        if value is None:
            return RuleResult(
                rule_name=self.name,
                passed=False,
                severity=self.severity,
                message=f"Field '{self.field_name}' is null",
                actual_value=None,
                expected=f"[{self.min_value}, {self.max_value}]",
            )
        try:
            v = float(value)
        except (TypeError, ValueError):
            return RuleResult(
                rule_name=self.name,
                passed=False,
                severity=self.severity,
                message=f"Field '{self.field_name}' is not numeric",
                actual_value=value,
            )
        passed = True
        if self.min_value is not None:
            if self.inclusive:
                passed = passed and v >= self.min_value
            else:
                passed = passed and v > self.min_value
        if self.max_value is not None:
            if self.inclusive:
                passed = passed and v <= self.max_value
            else:
                passed = passed and v < self.max_value
        return RuleResult(
            rule_name=self.name,
            passed=passed,
            severity=self.severity,
            message=f"Value out of range [{self.min_value}, {self.max_value}]",
            actual_value=v,
            expected=f"[{self.min_value}, {self.max_value}]",
        )


class EnumRule(QualityRule):
    """枚举值校验"""

    def __init__(
        self,
        field_name: str,
        allowed_values: List[Any],
        severity: RuleSeverity = RuleSeverity.ERROR,
    ):
        super().__init__(f"enum_{field_name}", field_name, severity)
        self.allowed = set(allowed_values)

    def check(self, record: Dict[str, Any]) -> RuleResult:
        value = record.get(self.field_name)
        passed = value in self.allowed
        return RuleResult(
            rule_name=self.name,
            passed=passed,
            severity=self.severity,
            message=f"Value not in allowed set {sorted(self.allowed)}",
            actual_value=value,
            expected=sorted(self.allowed),
        )


class RegexRule(QualityRule):
    """正则表达式校验"""

    def __init__(
        self,
        field_name: str,
        pattern: str,
        severity: RuleSeverity = RuleSeverity.ERROR,
    ):
        super().__init__(f"regex_{field_name}", field_name, severity)
        self.pattern = re.compile(pattern)

    def check(self, record: Dict[str, Any]) -> RuleResult:
        value = record.get(self.field_name)
        if value is None:
            passed = False
        else:
            passed = bool(self.pattern.match(str(value)))
        return RuleResult(
            rule_name=self.name,
            passed=passed,
            severity=self.severity,
            message=f"Pattern mismatch: {self.pattern.pattern}",
            actual_value=value,
            expected=self.pattern.pattern,
        )


class CustomRule(QualityRule):
    """自定义规则（callable）"""

    def __init__(
        self,
        name: str,
        check_fn: Callable[[Dict[str, Any]], bool],
        message: str = "",
        severity: RuleSeverity = RuleSeverity.ERROR,
    ):
        super().__init__(name, field_name="*", severity=severity)
        self.check_fn = check_fn
        self.default_message = message

    def check(self, record: Dict[str, Any]) -> RuleResult:
        try:
            passed = bool(self.check_fn(record))
        except Exception as e:
            passed = False
            return RuleResult(
                rule_name=self.name,
                passed=False,
                severity=self.severity,
                message=f"Custom rule raised: {e}",
                actual_value=None,
            )
        return RuleResult(
            rule_name=self.name,
            passed=passed,
            severity=self.severity,
            message=self.default_message or "Custom check failed",
            actual_value=None,
        )


# ---------------------------------------------------------------------------
# Check 编排器
# ---------------------------------------------------------------------------

@dataclass
class CheckConfig:
    """检查配置"""
    name: str
    dataset_name: str
    rules: List[QualityRule]
    strategy: RuleStrategy = RuleStrategy.ALL_PASS
    fail_on_critical: bool = True


class QualityCheck:
    """质量检查编排器"""

    def __init__(self, config: CheckConfig):
        self.config = config

    async def run(self, records: List[Dict[str, Any]]) -> QualityReport:
        """对一批记录执行检查"""
        report = QualityReport(
            check_name=self.config.name,
            dataset_name=self.config.dataset_name,
        )
        if not records:
            return report

        # 每条记录聚合为一个 rule × record 的结果矩阵
        # 这里采用：每条规则对所有记录检查，记录失败率
        per_rule_results: Dict[str, List[bool]] = {r.name: [] for r in self.config.rules}
        per_rule_messages: Dict[str, List[str]] = {r.name: [] for r in self.config.rules}
        per_rule_severity: Dict[str, RuleSeverity] = {r.name: r.severity for r in self.config.rules}

        for record in records:
            for rule in self.config.rules:
                try:
                    res = rule.check(record)
                    per_rule_results[rule.name].append(res.passed)
                    if not res.passed:
                        per_rule_messages[rule.name].append(res.message)
                except Exception as e:
                    per_rule_results[rule.name].append(False)
                    per_rule_messages[rule.name].append(f"Rule raised: {e}")

        # 聚合为 RuleResult（按 100% 通过为 pass）
        for rule in self.config.rules:
            results = per_rule_results[rule.name]
            total = len(results)
            passed_count = sum(results)
            rule_passed = passed_count == total
            report.add_result(RuleResult(
                rule_name=rule.name,
                passed=rule_passed,
                severity=per_rule_severity[rule.name],
                message=(
                    f"Passed {passed_count}/{total} records"
                    if rule_passed
                    else f"Failed {total - passed_count}/{total} records: {per_rule_messages[rule.name][:3]}"
                ),
            ))

        return report
