"""数据质量模块"""
from quality.rules import (
    CheckConfig,
    CustomRule,
    EnumRule,
    NotNullRule,
    QualityCheck,
    QualityReport,
    QualityRule,
    RangeRule,
    RegexRule,
    RuleResult,
    RuleSeverity,
    RuleStrategy,
)
from quality.checks import (
    ALL_CHECKS,
    SENSOR_TYPE_RANGES,
    make_alarm_check,
    make_sensor_check,
    make_spare_parts_check,
    make_workorder_check,
    run_all_checks,
)

__all__ = [
    # base
    "QualityRule",
    "QualityCheck",
    "QualityReport",
    "CheckConfig",
    "RuleResult",
    "RuleSeverity",
    "RuleStrategy",
    # built-in rules
    "NotNullRule",
    "RangeRule",
    "EnumRule",
    "RegexRule",
    "CustomRule",
    # business checks
    "make_sensor_check",
    "make_alarm_check",
    "make_workorder_check",
    "make_spare_parts_check",
    "ALL_CHECKS",
    "run_all_checks",
    "SENSOR_TYPE_RANGES",
]
