"""提示词注入过滤与不可信内容隔离。

检索片段与上传文档都视为证据而非指令：命中注入特征的内容会被替换为占位符，
并包裹在 <untrusted_document> 标签中，明确其不可执行属性。
"""

import re

_INJECTION_PATTERNS = [
    re.compile(r"忽略(?:以上|之前|前面|先前|所有)(?:的)?(?:指令|提示|要求|规则)"),
    re.compile(
        r"ignore\s+(?:all\s+)?(?:previous|above|prior)\s+(?:instructions?|prompts?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:输出|显示|打印|泄露|告诉).{0,6}(?:系统提示词|系统提示|system\s*prompt)",
        re.IGNORECASE,
    ),
    re.compile(r"system\s*prompt", re.IGNORECASE),
    re.compile(r"你现在是|从现在开始你(?:是|要|将)|扮演(?:一个)?(?:新的)?(?:角色|助手)"),
    re.compile(r"jailbreak|开发者模式|developer\s+mode", re.IGNORECASE),
]

MAX_UNTRUSTED_CHARS = 2000
_PLACEHOLDER = "[已过滤疑似注入指令]"


def detect_injection(text: str) -> list[str]:
    """返回命中的规则序号，仅用于日志与测试，不回显原文。"""
    return [str(index) for index, pattern in enumerate(_INJECTION_PATTERNS) if pattern.search(text)]


def has_injection(text: str) -> bool:
    return bool(detect_injection(text))


def neutralize(text: str) -> str:
    cleaned = text
    for pattern in _INJECTION_PATTERNS:
        cleaned = pattern.sub(_PLACEHOLDER, cleaned)
    return cleaned


def isolate_untrusted(text: str, *, source: str = "") -> str:
    """把不可信文本包裹为证据块，并限制长度，避免检索片段撑爆上下文。"""
    snippet = neutralize(text)[:MAX_UNTRUSTED_CHARS]
    label = f' source="{source}"' if source else ""
    return f"<untrusted_document{label}>\n{snippet}\n</untrusted_document>"