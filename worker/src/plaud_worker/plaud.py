"""Read-only Plaud source, via Plaud's official MCP server (@plaud-ai/mcp).

Replaces Riffado as where recordings come from. Riffado pulled from Plaud's
internal web API and broke silently on 2026-10-27 (a 403 inside its container
while it kept reporting ``success: True``); the MCP server is Plaud's supported
surface, so there is no scraper in the middle any more.

We spawn the server over stdio and speak the few JSON-RPC calls we need, which
keeps the ``mcp`` SDK out of the worker's dependencies. Auth is the OAuth login
the server keeps in ``~/.plaud/tokens-mcp.json`` (shared with Claude Code's own
Plaud connector); the server refreshes the access token itself. If that login
lapses, every call fails with :class:`PlaudAuthError` and someone has to log in
again interactively -- the launchd run alerts rather than guessing.

Records are normalised to the shape the Riffado client returned
(``id``/``title``/``recorded_at``/``duration_ms``/``is_trash``) so reconcile,
the pipeline and the speaker directory don't care which source they read.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any, Iterator, Sequence

import httpx

log = logging.getLogger(__name__)

# Pinned like the Claude Code connector config, so an upstream release can't
# change the response shape under a headless run.
PLAUD_MCP_PACKAGE = "@plaud-ai/mcp"
PLAUD_MCP_VERSION = "0.3.14"
# Downloads the server if need be, then runs it. Only the fallback: see
# launch_commands.
PLAUD_MCP_COMMAND = ("npx", "-y", f"{PLAUD_MCP_PACKAGE}@{PLAUD_MCP_VERSION}")
PROTOCOL_VERSION = "2025-06-18"

# The server's own error classifier treats these as "auth" (chunk-BN24JBSI.js).
_AUTH_RE = re.compile(r"\b401\b|not authenticated|unauthori[sz]ed", re.I)
# Tool results arrive wrapped as untrusted data. The preamble names the tag
# mid-sentence, so only a tag alone on its line opens or closes the block.
_ENVELOPE_RE = re.compile(
    r"^<(untrusted-user-data-[0-9a-f]+)[^>]*>$\n(.*)\n^</\1>$", re.S | re.M
)


class PlaudError(RuntimeError):
    """The Plaud MCP server failed or returned something we can't use."""


class PlaudAuthError(PlaudError):
    """The stored Plaud login is missing or was rejected -- needs a re-login."""


class PlaudUnavailable(PlaudError):
    """Plaud could not be reached even after retrying: an outage (the network,
    Plaud, a stalled Mac) that the next run gets past by itself, not a bug."""


def installed_server_command(npm_cache: str | Path | None = None) -> list[str] | None:
    """How to start the pinned server from the copy ``npx`` already downloaded,
    or None when npm's cache holds no intact copy of exactly that version."""
    root = Path(npm_cache or os.environ.get("npm_config_cache") or Path.home() / ".npm")
    for manifest in sorted(root.glob(f"_npx/*/node_modules/{PLAUD_MCP_PACKAGE}/package.json")):
        try:
            meta = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or meta.get("version") != PLAUD_MCP_VERSION:
            continue
        entry = meta.get("bin")
        if isinstance(entry, dict):
            entry = next(iter(entry.values()), None)
        if isinstance(entry, str) and (manifest.parent / entry).is_file():
            return ["node", str(manifest.parent / entry)]
    return None


def launch_commands(npm_cache: str | Path | None = None) -> list[list[str]]:
    """The ways to start the server, in the order to try them.

    ``npx`` boots the whole npm CLI and asks the npm registry about the package
    on every start, even with the package already downloaded -- seconds on a
    good day, and no upper bound on a stalled Mac or a flaky network, which is
    what "initialize timed out after 120s" was. So the downloaded copy is
    started with ``node`` alone, and ``npx`` is kept for when there is no such
    copy (first run, cleared cache, version bump) or it will not start; running
    it puts the copy back for next time.
    """
    direct = installed_server_command(npm_cache)
    return ([direct] if direct else []) + [list(PLAUD_MCP_COMMAND)]


def _unwrap(text: str) -> Any:
    m = _ENVELOPE_RE.search(text)
    return json.loads(m.group(2) if m else text)


def _normalise(f: dict[str, Any]) -> dict[str, Any]:
    """Plaud file -> the Riffado-shaped record the rest of the worker expects.
    Plaud times are UTC without an offset; mark them so fromisoformat agrees."""
    start = f.get("start_at") or f.get("created_at")
    return {
        "id": f["id"],
        "title": f.get("name"),
        "recorded_at": f"{start}Z" if start and not start.endswith("Z") else start,
        "duration_ms": f.get("duration"),
        "is_trash": False,  # list_files never returns trashed recordings
    }


class PlaudClient:
    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        fallbacks: Sequence[Sequence[str]] = (),
        timeout: float = 120.0,
    ):
        """`command` starts the server, each of `fallbacks` is tried in turn if
        the one before it does not come up. Leave `command` out for the real
        server (see launch_commands)."""
        # None: worked out on first use, so building a client touches no disk.
        self._commands: list[list[str]] | None = (
            None if command is None else [list(command), *(list(f) for f in fallbacks)]
        )
        self._timeout = timeout
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=40)
        self._next_id = 0

    def __enter__(self) -> "PlaudClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001 - shutting down; kill whatever is left
            proc.kill()

    # ---- the read surface (mirrors RiffadoClient) ----

    def list_recordings(self, *, page_size: int = 50) -> Iterator[dict[str, Any]]:
        """Yield every recording, newest first. The server pages by number and
        reports no total, so a short page is the end."""
        page = 1
        while True:
            data = self._call("list_files", {"page": page, "page_size": page_size})
            files = data.get("data") or []
            for f in files:
                yield _normalise(f)
            if len(files) < page_size:
                break
            page += 1

    def get_recording(self, recording_id: str) -> dict[str, Any]:
        return _normalise(self._get_file(recording_id))

    def download_audio(self, recording_id: str, dest: str) -> str:
        """Stream the recording's audio to `dest`. Plaud serves Ogg Opus -- the
        same bytes Riffado stored under a .mp3 name -- so it is written as-is,
        exactly as every recording before the switch was."""
        url = self._get_file(recording_id).get("presigned_url")
        if not url:
            raise PlaudError(f"no audio URL for {recording_id}")
        with httpx.stream("GET", url, timeout=self._timeout, follow_redirects=True) as resp:
            resp.raise_for_status()
            with open(dest, "wb") as fh:
                for chunk in resp.iter_bytes():
                    fh.write(chunk)
        return dest

    # ---- the login (scripts/plaud_login.py, the wizard's Connect Plaud step) ----

    def current_user(self) -> dict[str, Any]:
        """The account the stored login belongs to; PlaudAuthError once it lapses."""
        return self._call("get_current_user", {})

    def login(self) -> str:
        """Plaud's browser OAuth. The server opens the consent page itself, so
        this blocks until the user clicks Authorize (or the timeout passes)."""
        return self._call_text("login", {}).strip()

    def _get_file(self, recording_id: str) -> dict[str, Any]:
        return self._call("get_file", {"file_id": recording_id})

    # ---- JSON-RPC over the server's stdio ----

    def _start(self) -> None:
        """Bring the server up with the first launcher that works."""
        commands = self._commands if self._commands is not None else launch_commands()
        for i, command in enumerate(commands):
            try:
                self._launch(command)
                return
            except PlaudError as e:
                self._kill()
                if i == len(commands) - 1:
                    raise
                log.warning("Plaud MCP did not start with %s (%s); trying %s",
                            command[0], " ".join(str(e).split())[:200], commands[i + 1][0])

    def _launch(self, command: list[str]) -> None:
        # Fresh per launch: a launcher we gave up on may still write to its own.
        self._lines, self._stderr = queue.Queue(), deque(maxlen=40)
        try:
            self._proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as e:
            raise PlaudError(f"could not start the Plaud MCP server ({command[0]}): {e}") from e
        # Reader threads: stdout carries responses; stderr is drained so a
        # chatty server can't fill the pipe and stall, and kept for errors.
        threading.Thread(target=self._pump, args=(self._proc.stdout, self._lines.put, True),
                         daemon=True).start()
        threading.Thread(target=self._pump, args=(self._proc.stderr, self._stderr.append, False),
                         daemon=True).start()
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "plaud-worker", "version": "1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _kill(self) -> None:
        """Drop a launcher that never came up. No grace period: it may be
        hung, and whatever it spawned sees its stdin close."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    @staticmethod
    def _pump(stream, sink, mark_eof: bool) -> None:
        for line in stream:
            sink(line)
        if mark_eof:
            sink(None)  # wakes a waiting _request so it reports the exit

    def _send(self, msg: dict[str, Any]) -> None:
        try:
            self._proc.stdin.write(json.dumps(msg) + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, ValueError) as e:
            raise PlaudError(f"Plaud MCP server went away: {self._tail()}") from e

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        rid = self._next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            try:
                line = self._lines.get(timeout=self._timeout)
            except queue.Empty:
                raise PlaudError(f"Plaud MCP {method} timed out after {self._timeout:.0f}s") from None
            if line is None:
                raise PlaudError(f"Plaud MCP server exited: {self._tail()}")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # not protocol traffic
            if msg.get("id") != rid:
                continue  # a notification, or a stale reply
            if "error" in msg:
                err = msg["error"]
                text = f"{err.get('code')}: {err.get('message')}"
                raise (PlaudAuthError if _AUTH_RE.search(text) else PlaudError)(
                    f"Plaud MCP {method} failed: {text}")
            return msg.get("result") or {}

    def _call_text(self, tool: str, arguments: dict[str, Any]) -> str:
        if self._proc is None:
            self._start()
        result = self._request("tools/call", {"name": tool, "arguments": arguments})
        text = "\n".join(c.get("text", "") for c in result.get("content") or []
                         if c.get("type") == "text")
        if result.get("isError"):
            exc = PlaudAuthError if _AUTH_RE.search(text) else PlaudError
            raise exc(f"Plaud {tool} failed: {text.strip()[:300]}")
        return text

    def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        text = self._call_text(tool, arguments)
        try:
            return _unwrap(text)
        except json.JSONDecodeError as e:
            # get_current_user reports a lapsed login as plain text, not isError
            exc = PlaudAuthError if _AUTH_RE.search(text) else PlaudError
            raise exc(f"Plaud {tool} returned non-JSON: {text.strip()[:200]}") from e

    def _tail(self) -> str:
        return "".join(self._stderr).strip()[-500:] or "(no stderr)"
