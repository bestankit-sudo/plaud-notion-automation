"""Pure argv builders for installer steps — list[str], never shell strings
(injection-safe). Paths are passed in already-resolved."""

from __future__ import annotations

from pathlib import Path


def brew_install(brew: str, formula: str) -> list[str]:
    return [brew, "install", formula]


def make_ml_venv(py312: str, repo_root: Path) -> list[str]:
    return [py312, "-m", "venv", str(repo_root / "worker" / ".venv-ml")]


def pip_upgrade(venv_py: Path) -> list[str]:
    return [str(venv_py), "-m", "pip", "install", "--upgrade", "pip"]


def pip_install_ml(venv_py: Path, repo_root: Path) -> list[str]:
    return [str(venv_py), "-m", "pip", "install", "-r",
            str(repo_root / "worker" / "requirements-ml.txt")]


def plaud_login(repo_root: Path, *, check: bool = False) -> list[str]:
    """The worker's Plaud login script (--check: only report whether the login is
    live). Runs on worker/.venv, the venv ./run creates and the dashboard runs on —
    it has httpx, all plaud.py needs — so it works before the ML venv exists."""
    worker = repo_root / "worker"
    argv = ["/usr/bin/env", f"PYTHONPATH={worker / 'src'}",
            str(worker / ".venv" / "bin" / "python"), str(worker / "scripts" / "plaud_login.py")]
    return argv + ["--check"] if check else argv
