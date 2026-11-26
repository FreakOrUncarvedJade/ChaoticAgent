"""提示词外置：文件即事实源，版本号取内容哈希，用于审计归因与回滚。"""

from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from pathlib import Path

from ssa.common.errors import NotFoundError

_PROMPT_DIR = Path(__file__).parent


@dataclass(frozen=True)
class Prompt:
    name: str
    text: str
    version: str


def prompt_version(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()[:8]


@cache
def load_prompt(name: str) -> Prompt:
    path = _PROMPT_DIR / f"{name}.md"
    if not path.is_file():
        raise NotFoundError("提示词不存在", details={"prompt": name})
    text = path.read_text(encoding="utf-8").strip()
    return Prompt(name=name, text=text, version=prompt_version(text))
