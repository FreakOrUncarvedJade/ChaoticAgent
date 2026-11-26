import pytest

from ssa.common.errors import NotFoundError
from ssa.prompts import load_prompt, prompt_version


def test_version_is_content_hash():
    prompt = load_prompt("parse_requirement.system")
    assert prompt.version == prompt_version(prompt.text)
    assert len(prompt.version) == 8


def test_loader_is_cached_and_deterministic():
    assert load_prompt("parse_requirement.system") is load_prompt("parse_requirement.system")
    assert prompt_version("abc") == prompt_version("abc")


def test_missing_prompt_fails_loud():
    with pytest.raises(NotFoundError):
        load_prompt("no_such_prompt")


def test_parse_prompt_states_json_contract():
    text = load_prompt("parse_requirement.system").text
    assert "params" in text
    assert "level=soft" in text
    assert "rest_between_shifts" in text
