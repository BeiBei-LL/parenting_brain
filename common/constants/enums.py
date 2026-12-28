"""内容与检索枚举常量及归一化函数。"""

CONTENT_TYPES = ("育儿建议", "专家文章", "亲子案例", "沟通话术", "知识科普", "其他")
AGE_GROUPS = ("0-3岁", "3-6岁", "6-12岁", "12+岁", "通用", "其他")
PROBLEM_TYPES = ("情绪管理", "行为引导", "学习能力", "社交能力", "亲子沟通", "通用", "其他")

FALLBACK_GENERAL = "通用"
FALLBACK_OTHER = "其他"


def _normalize(value: str | None, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str):
        return FALLBACK_OTHER
    text = value.strip()
    if text in allowed:
        return text
    return FALLBACK_OTHER


def normalize_content_type(value: str | None) -> str:
    return _normalize(value, CONTENT_TYPES)


def normalize_age_group(value: str | None) -> str:
    return _normalize(value, AGE_GROUPS)


def normalize_problem_type(value: str | None) -> str:
    return _normalize(value, PROBLEM_TYPES)


def expand_filter_value(value: str) -> list[str]:
    """具体枚举值并入「通用」；通用/其他/空值不扩展。"""
    if not isinstance(value, str):
        return []
    text = value.strip()
    if not text:
        return []
    if text in (FALLBACK_GENERAL, FALLBACK_OTHER):
        return [text]
    return [text, FALLBACK_GENERAL]
