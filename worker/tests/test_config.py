import pytest

import plaud_worker.config as config_mod
from plaud_worker.appconfig import AppConfig
from plaud_worker.config import Settings


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    """Neutralize dotenv loading and clear secret env vars so Settings.load()
    sees only what each test sets."""
    monkeypatch.setattr(config_mod, "SHARED_SECRETS", tmp_path / "nope-secrets.env")
    monkeypatch.setattr(config_mod, "WORKER_ENV", tmp_path / "nope.env")
    for var in [
        "NOTION_TOKEN", "NOTION_TOKEN_MEETINGS", "NOTION_TEST_PARENT_PAGE_ID", "NOTION_PARENT_PAGE_ID",
        "OPENAI_API_KEY_PERSONAL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
        "TRANSCRIPTION_PROVIDER", "DEEPINFRA_API_KEY",
    ]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("WORKER_STATE_DIR", str(tmp_path / "state"))
    return tmp_path


def _write_appconfig(tmp_path, **kw):
    AppConfig(**kw).save(tmp_path / "state")


def test_local_destination_needs_no_notion_creds(isolated_env, monkeypatch):
    _write_appconfig(isolated_env, destination="local",
                     summarizer_provider="openai", summarizer_model="gpt-5.5")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    s = Settings.load()
    assert s.destination == "local"
    assert s.notion_token is None
    assert s.summarizer_provider == "openai"
    assert s.openai_api_key == "sk-test"


def test_anthropic_provider_requires_anthropic_key(isolated_env):
    _write_appconfig(isolated_env, destination="local",
                     summarizer_provider="anthropic", summarizer_model="claude-opus-4-8")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        Settings.load()


def test_notion_destination_requires_token(isolated_env, monkeypatch):
    _write_appconfig(isolated_env, destination="notion",
                     summarizer_provider="openai", summarizer_model="gpt-5.5")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
        Settings.load()


def test_notion_happy_path(isolated_env, monkeypatch):
    _write_appconfig(isolated_env, destination="notion",
                     summarizer_provider="anthropic", summarizer_model="claude-opus-4-8")
    monkeypatch.setenv("NOTION_TOKEN", "secret_tok")
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", "page-xyz")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ak-test")
    s = Settings.load()
    assert s.notion_token == "secret_tok"
    assert s.notion_parent_page_id == "page-xyz"
    assert s.anthropic_api_key == "ak-test"
    assert s.summarizer_model == "claude-opus-4-8"


def test_notion_meetings_token_takes_precedence(isolated_env, monkeypatch):
    """The meetings-only integration (NOTION_TOKEN_MEETINGS) wins over the
    full-access NOTION_TOKEN when both are set; NOTION_TOKEN remains the fallback."""
    _write_appconfig(isolated_env, destination="notion",
                     summarizer_provider="openai", summarizer_model="gpt-5.5")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", "page-xyz")
    monkeypatch.setenv("NOTION_TOKEN", "full_tok")
    monkeypatch.setenv("NOTION_TOKEN_MEETINGS", "meetings_tok")
    assert Settings.load().notion_token == "meetings_tok"
    monkeypatch.delenv("NOTION_TOKEN_MEETINGS")
    assert Settings.load().notion_token == "full_tok"


def _local_openai(isolated_env, monkeypatch, **kw):
    _write_appconfig(isolated_env, destination="local",
                     summarizer_provider="openai", summarizer_model="gpt-5.5", **kw)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")


def test_transcription_defaults_to_local(isolated_env, monkeypatch):
    monkeypatch.delenv("TRANSCRIPTION_PROVIDER", raising=False)
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)
    _local_openai(isolated_env, monkeypatch)
    s = Settings.load()
    assert s.transcription_provider == "local"
    assert s.deepinfra_api_key is None


def test_deepinfra_transcription_requires_key(isolated_env, monkeypatch):
    monkeypatch.delenv("TRANSCRIPTION_PROVIDER", raising=False)
    monkeypatch.delenv("DEEPINFRA_API_KEY", raising=False)
    _local_openai(isolated_env, monkeypatch, transcription_provider="deepinfra")
    with pytest.raises(RuntimeError, match="DEEPINFRA_API_KEY"):
        Settings.load()
    monkeypatch.setenv("DEEPINFRA_API_KEY", "di-test")
    s = Settings.load()
    assert s.transcription_provider == "deepinfra"
    assert s.deepinfra_api_key == "di-test"


def test_transcription_env_overrides_wizard_choice(isolated_env, monkeypatch):
    _local_openai(isolated_env, monkeypatch, transcription_provider="local")
    monkeypatch.setenv("TRANSCRIPTION_PROVIDER", "DeepInfra")
    monkeypatch.setenv("DEEPINFRA_API_KEY", "di-test")
    assert Settings.load().transcription_provider == "deepinfra"


def test_unknown_transcription_provider_is_rejected(isolated_env, monkeypatch):
    _local_openai(isolated_env, monkeypatch)
    monkeypatch.setenv("TRANSCRIPTION_PROVIDER", "whisperx")
    with pytest.raises(RuntimeError, match="transcription_provider"):
        Settings.load()
