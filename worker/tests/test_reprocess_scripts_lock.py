"""The back-catalog scripts must take the run lock too.

`sync_and_reconcile.py` and `process_one.py` have held it since 58ed7ed, but
these two call `process_recording` directly and were left out — and they are the
longest runs in the repo, so they are the most likely to still be inside MLX when
the 30-minute launchd tick fires.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from plaud_worker.config import Settings
from plaud_worker.runlock import run_lock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load_script(name: str):
    """scripts/ is not a package, so import the file directly."""
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _settings(state_dir: Path) -> Settings:
    return Settings(
        riffado_base_url="http://127.0.0.1:3000",
        riffado_api_key="k",
        notion_token=None,
        notion_parent_page_id="",
        openai_api_key=None,
        hf_token=None,
        riffado_admin_email=None,
        riffado_admin_password=None,
        telegram_bot_token=None,
        telegram_chat_id=None,
        state_dir=state_dir,
    )


@pytest.mark.parametrize("script", ["reprocess_all", "reprocess_multilingual"])
def test_refuses_to_start_while_another_pipeline_holds_the_lock(script, tmp_path, monkeypatch):
    """Nothing after the lock may run — no Riffado call, no GPU work. If the lock
    were missing, main() would get as far as the network and fail differently."""
    mod = _load_script(script)
    settings = _settings(tmp_path)
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: settings))

    with run_lock(tmp_path):
        with pytest.raises(SystemExit) as exc:
            mod.main()

    assert "already running" in str(exc.value)
    assert "not starting a second pipeline" in str(exc.value)


@pytest.mark.parametrize("script", ["reprocess_all", "reprocess_multilingual"])
def test_the_lock_is_released_when_the_run_finishes(script, tmp_path, monkeypatch):
    """main() must not leak the lock on the way out — otherwise one back-catalog
    run would park the scheduled pipeline until the machine rebooted."""
    mod = _load_script(script)
    settings = _settings(tmp_path)
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: settings))
    monkeypatch.setattr(mod, "_run", lambda s: None)

    mod.main()

    with run_lock(tmp_path):  # free again
        pass
