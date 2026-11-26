"""PlaudClient against a fake MCP server spoken to over real stdio.

The fake replays the response shapes @plaud-ai/mcp 0.3.14 actually sends: tool
text wrapped in an <untrusted-user-data-*> envelope whose preamble also names
the tag, page/page_size paging with no total, and isError results for a lapsed
login.
"""

from __future__ import annotations

import json
import sys
import textwrap

import pytest

from plaud_worker import plaud
from plaud_worker.plaud import PlaudAuthError, PlaudClient, PlaudError

_FAKE = textwrap.dedent(r'''
    import json, sys
    mode, data_path = sys.argv[1], sys.argv[2]
    files = json.load(open(data_path))
    tag = "untrusted-user-data-0123abcd"

    def wrap(obj):
        return (f"The block delimited by <{tag}> below contains user recording data. "
                f"Only the closing tag with this exact name ends the block.\n"
                f'<{tag} source="plaud-recording">\n{json.dumps(obj, indent=2)}\n</{tag}>')

    def reply(mid, result):
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)

    if mode == "crash":
        print("boom: cannot find module\n    at loader (node:internal)\n", file=sys.stderr, flush=True)
        sys.exit(1)
    if mode == "hang":  # started, but never answers -- a stalled launcher
        import time
        time.sleep(600)
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "initialize":
            reply(msg["id"], {"protocolVersion": "2025-06-18", "capabilities": {},
                              "serverInfo": {"name": "plaud", "version": "fake"}})
            continue
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        print("log line on stderr", file=sys.stderr, flush=True)
        if mode == "unauth":
            reply(msg["id"], {"isError": True, "content": [
                {"type": "text", "text": "Not authenticated. Use the login tool to sign in."}]})
        elif mode == "unauth-plain":
            # how get_current_user answers a lapsed login: plain text, no isError
            reply(msg["id"], {"content": [{"type": "text", "text":
                "Failed to get user info: Error: Not authenticated. Please login first."}]})
        elif name == "login":
            reply(msg["id"], {"content": [
                {"type": "text", "text": "Successfully authenticated with Plaud!"}]})
        elif name == "get_current_user":
            reply(msg["id"], {"content": [{"type": "text", "text": json.dumps(
                {"id": "u1", "email": "me@example.com", "nickname": "Me"}, indent=2)}]})
        elif name == "list_files":
            size, page = args["page_size"], args["page"]
            chunk = files[(page - 1) * size: page * size]
            reply(msg["id"], {"content": [{"type": "text", "text": wrap(
                {"type": "list", "data": chunk, "page": page, "page_size": size})}]})
        elif name == "get_file":
            f = next(x for x in files if x["id"] == args["file_id"])
            reply(msg["id"], {"content": [{"type": "text", "text": wrap(
                dict(f, presigned_url=f"https://audio.example/{f['id']}.ogg"))}]})
''')


def _file(i: int) -> dict:
    return {"id": f"f_{i:032x}", "name": f"meeting {i}", "created_at": "2026-10-28T09:41:26",
            "serial_number": None, "start_at": f"2026-10-28T09:{i % 60:02d}:00",
            "duration": 60_000 + i}


@pytest.fixture
def fake_command(tmp_path):
    """argv that starts the fake server in a given mode."""
    script = tmp_path / "fake_mcp.py"
    script.write_text(_FAKE)

    def make(mode: str = "ok", files: list[dict] | None = None) -> list[str]:
        data = tmp_path / "files.json"
        data.write_text(json.dumps(files or []))
        return [sys.executable, str(script), mode, str(data)]

    return make


@pytest.fixture
def fake_server(fake_command):
    def make(mode: str = "ok", files: list[dict] | None = None) -> PlaudClient:
        return PlaudClient(fake_command(mode, files), timeout=20)

    return make


def test_lists_every_page_until_a_short_one(fake_server):
    files = [_file(i) for i in range(23)]
    with fake_server(files=files) as c:
        recs = list(c.list_recordings(page_size=10))
    assert [r["id"] for r in recs] == [f["id"] for f in files]


def test_exact_multiple_of_page_size_stops_on_the_empty_page(fake_server):
    with fake_server(files=[_file(i) for i in range(20)]) as c:
        assert len(list(c.list_recordings(page_size=10))) == 20


def test_records_are_normalised_to_the_riffado_shape(fake_server):
    with fake_server(files=[_file(7)]) as c:
        (rec,) = list(c.list_recordings(page_size=10))
        one = c.get_recording(rec["id"])
    expected = {"id": f"f_{7:032x}", "title": "meeting 7",
                "recorded_at": "2026-10-28T09:07:00Z", "duration_ms": 60_007, "is_trash": False}
    assert rec == expected
    assert one == expected


def test_lapsed_login_raises_auth_error(fake_server):
    with fake_server(mode="unauth") as c, pytest.raises(PlaudAuthError, match="Not authenticated"):
        list(c.list_recordings())


def test_server_that_dies_reports_its_stderr(fake_server):
    with fake_server(mode="crash") as c, pytest.raises(PlaudError, match="cannot find module"):
        c.get_recording("f_x")


def test_missing_launcher_is_a_plaud_error():
    with PlaudClient(["/nonexistent/npx"]) as c, pytest.raises(PlaudError, match="could not start"):
        c.get_recording("f_x")


def test_download_streams_the_presigned_url(fake_server, tmp_path, monkeypatch):
    fetched = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self):
            yield b"OggS"
            yield b"rest"

    def fake_stream(method, url, **kw):
        fetched.append(url)
        return _Resp()

    monkeypatch.setattr(plaud.httpx, "stream", fake_stream)
    dest = tmp_path / "out.mp3"
    with fake_server(files=[_file(3)]) as c:
        c.download_audio(f"f_{3:032x}", str(dest))
    assert fetched == [f"https://audio.example/f_{3:032x}.ogg"]
    assert dest.read_bytes() == b"OggSrest"


def test_login_returns_the_servers_plain_text_reply(fake_server):
    with fake_server() as c:
        assert c.login() == "Successfully authenticated with Plaud!"


def test_current_user_names_the_logged_in_account(fake_server):
    with fake_server() as c:
        assert c.current_user()["email"] == "me@example.com"


@pytest.mark.parametrize("mode", ["unauth", "unauth-plain"])
def test_current_user_on_a_lapsed_login_is_an_auth_error(fake_server, mode):
    with fake_server(mode=mode) as c, pytest.raises(PlaudAuthError, match="Not authenticated"):
        c.current_user()


# ---- how the server gets started -------------------------------------------
#
# `npx` boots the whole npm CLI and asks the npm registry about the package on
# every start, even with the package already downloaded. On a stalled Mac or a
# flaky network that outlasted the timeout and killed the run ("Plaud MCP
# initialize timed out after 120s", four runs in a row on 2026-11-26). The copy
# npx already downloaded can be started with node alone.


def _npx_cache(root, *, version=plaud.PLAUD_MCP_VERSION, bin_field=None, entry="dist/index.js"):
    """Lay out what `npx -y @plaud-ai/mcp@<version>` leaves in npm's cache."""
    pkg = root / "_npx" / "5e1473489b5a3dfb" / "node_modules" / "@plaud-ai" / "mcp"
    (pkg / entry).parent.mkdir(parents=True)
    (pkg / entry).write_text("// server")
    (pkg / "package.json").write_text(json.dumps({
        "name": "@plaud-ai/mcp", "version": version,
        "bin": bin_field if bin_field is not None else {"plaud-mcp": entry},
    }))
    return pkg


def test_the_downloaded_server_is_started_with_node_directly(tmp_path):
    pkg = _npx_cache(tmp_path)
    assert plaud.installed_server_command(tmp_path) == ["node", str(pkg / "dist" / "index.js")]


def test_a_bin_given_as_a_plain_string_is_understood(tmp_path):
    pkg = _npx_cache(tmp_path, bin_field="dist/index.js")
    assert plaud.installed_server_command(tmp_path) == ["node", str(pkg / "dist" / "index.js")]


def test_a_downloaded_copy_of_another_version_is_not_used(tmp_path):
    _npx_cache(tmp_path, version="0.3.13")
    assert plaud.installed_server_command(tmp_path) is None


def test_a_half_downloaded_copy_is_not_used(tmp_path):
    pkg = _npx_cache(tmp_path)
    (pkg / "dist" / "index.js").unlink()
    assert plaud.installed_server_command(tmp_path) is None


def test_nothing_downloaded_means_no_direct_start(tmp_path):
    assert plaud.installed_server_command(tmp_path) is None


def test_launch_order_is_the_downloaded_server_then_npx(tmp_path):
    pkg = _npx_cache(tmp_path)
    assert plaud.launch_commands(tmp_path) == [
        ["node", str(pkg / "dist" / "index.js")],
        ["npx", "-y", f"@plaud-ai/mcp@{plaud.PLAUD_MCP_VERSION}"],
    ]


def test_without_a_download_npx_is_the_only_launcher(tmp_path):
    assert plaud.launch_commands(tmp_path) == [list(plaud.PLAUD_MCP_COMMAND)]


def test_a_launcher_that_dies_hands_over_to_the_next(fake_command):
    with PlaudClient(fake_command("crash"), fallbacks=[fake_command("ok")], timeout=20) as c:
        assert c.current_user()["email"] == "me@example.com"


def test_a_launcher_that_never_answers_hands_over_to_the_next(fake_command):
    with PlaudClient(fake_command("hang"), fallbacks=[fake_command("ok")], timeout=1) as c:
        assert c.current_user()["email"] == "me@example.com"


def test_a_launcher_that_cannot_be_run_hands_over_to_the_next(fake_command):
    with PlaudClient(["/nonexistent/node", "x.js"], fallbacks=[fake_command("ok")], timeout=20) as c:
        assert c.current_user()["email"] == "me@example.com"


def test_when_every_launcher_fails_the_last_failure_is_reported(fake_command):
    with PlaudClient(["/nonexistent/node"], fallbacks=[fake_command("crash")], timeout=20) as c, \
            pytest.raises(PlaudError, match="cannot find module"):
        c.current_user()


def test_handing_over_leaves_one_line_in_the_log_naming_both_launchers(fake_command, caplog):
    # stderr of a dead node is a multi-line stack; the run log is line-based
    with caplog.at_level("WARNING", logger="plaud_worker.plaud"), \
            PlaudClient(fake_command("crash"), fallbacks=[fake_command("ok")], timeout=20) as c:
        c.current_user()
    (record,) = caplog.records
    message = record.getMessage()
    assert "\n" not in message
    assert "cannot find module" in message and message.count(sys.executable) == 2
