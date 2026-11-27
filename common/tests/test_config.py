from common.config import Settings

# Tests use _env_file=None so they never depend on a developer's local .env file.


def test_defaults_are_local_and_safe():
    s = Settings(_env_file=None)
    assert s.llm_provider == "mock"
    assert s.rag_enabled is False
    assert s.hitl_enabled is True
    assert s.solver_max_time_s == 30.0
    assert s.database_url.startswith("postgresql+asyncpg://")


def test_env_prefix_override(monkeypatch):
    monkeypatch.setenv("SSA_SOLVER_MAX_TIME_S", "5")
    assert Settings(_env_file=None).solver_max_time_s == 5.0


def test_auth_settings_defaults():
    s = Settings(_env_file=None)
    assert s.admin_username == "admin"
    assert s.admin_password
    assert s.settings_key == ""
    assert s.cookie_secure is False
