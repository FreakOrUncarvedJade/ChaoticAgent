import pytest

from common.config import DEFAULT_ADMIN_PASSWORD, Settings, validate_runtime_settings
from common.errors import ConfigurationError


def test_prod_rejects_default_admin_password():
    settings = Settings(
        env="prod",
        admin_password=DEFAULT_ADMIN_PASSWORD,
        service_token="tok",
        llm_provider="mock",
    )
    with pytest.raises(ConfigurationError) as exc:
        validate_runtime_settings(settings)
    assert exc.value.details["missing_or_default"] == ["SSA_ADMIN_PASSWORD"]


def test_prod_requires_service_token():
    settings = Settings(
        env="production",
        admin_password="strong-pass",
        service_token="",
        llm_provider="mock",
    )
    with pytest.raises(ConfigurationError) as exc:
        validate_runtime_settings(settings)
    assert "SSA_SERVICE_TOKEN" in exc.value.details["missing_or_default"]


def test_prod_accepts_hardened_settings():
    validate_runtime_settings(
        Settings(
            env="prod",
            admin_password="strong-pass",
            service_token="tok",
            llm_provider="mock",
        )
    )


def test_dev_allows_default_credentials():
    validate_runtime_settings(Settings(env="dev"))