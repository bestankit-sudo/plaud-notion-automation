"""scripts/plaud_login.py — the re-login the lapsed-login alert points at, and the
probe/action behind the setup wizard's Connect Plaud step."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from plaud_worker.plaud import PlaudAuthError, PlaudError

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plaud_login.py"


def _load():
    spec = importlib.util.spec_from_file_location("_script_plaud_login", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakePlaud:
    user: dict | Exception = {"email": "me@example.com"}
    login_reply: str | Exception = "Successfully authenticated with Plaud!"
    calls: list[str] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _give(self, what):
        if isinstance(what, Exception):
            raise what
        return what

    def current_user(self):
        _FakePlaud.calls.append("current_user")
        return self._give(self.user)

    def login(self):
        _FakePlaud.calls.append("login")
        return self._give(self.login_reply)


@pytest.fixture
def script(monkeypatch):
    mod = _load()
    _FakePlaud.calls = []
    monkeypatch.setattr(mod, "PlaudClient", _FakePlaud)
    monkeypatch.setattr(_FakePlaud, "user", {"email": "me@example.com"})
    monkeypatch.setattr(_FakePlaud, "login_reply", "Successfully authenticated with Plaud!")
    return mod


def _run(mod, monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["plaud_login.py", *argv])
    return mod.main()


def test_check_reports_the_account_without_logging_in(script, monkeypatch, capsys):
    assert _run(script, monkeypatch, "--check") == 0
    assert "connected as me@example.com" in capsys.readouterr().out
    assert _FakePlaud.calls == ["current_user"]


def test_check_on_a_lapsed_login_exits_1(script, monkeypatch, capsys):
    monkeypatch.setattr(_FakePlaud, "user", PlaudAuthError("Not authenticated"))
    assert _run(script, monkeypatch, "--check") == 1
    assert "not logged in" in capsys.readouterr().out


def test_check_when_plaud_is_unreachable_exits_2(script, monkeypatch, capsys):
    monkeypatch.setattr(_FakePlaud, "user", PlaudError("could not start npx"))
    assert _run(script, monkeypatch, "--check") == 2
    assert "could not reach Plaud" in capsys.readouterr().out


def test_login_then_confirms_who_it_logged_in_as(script, monkeypatch, capsys):
    assert _run(script, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "click Authorize" in out
    assert "connected as me@example.com" in out
    assert _FakePlaud.calls == ["login", "current_user"]


def test_login_that_times_out_fails(script, monkeypatch, capsys):
    monkeypatch.setattr(_FakePlaud, "login_reply", PlaudError("Plaud MCP tools/call timed out after 300s"))
    assert _run(script, monkeypatch) == 1
    assert "Plaud login failed" in capsys.readouterr().out
