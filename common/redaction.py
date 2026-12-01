"""敏感信息脱敏：入模与出站前统一调用，避免证件号、手机号、卡号进入模型或响应。"""

import re

# 与词边界无关的数字兜底：中文等非分隔字符紧邻时 \b 不命中，这里按形态长度直接脱敏。
_DIGIT_FALLBACK = re.compile(r"(?<!\d)(?:\d{17}[Xx]|\d{11,19})(?!\d)")


def mask_value(value: str) -> str:
    """敏感值只保留首 2 位与末 4 位，其余星号。"""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:2]}{'*' * (len(value) - 6)}{value[-4:]}"


def redact_text(text: str, patterns: list[str] | None = None) -> str:
    """先按业务敏感正则脱敏，再用数字形态兜底；幂等，可重复调用。"""
    masked = text
    for pattern in patterns or []:
        masked = re.sub(pattern, lambda match: mask_value(match.group(0)), masked)
    return _DIGIT_FALLBACK.sub(lambda match: mask_value(match.group(0)), masked)