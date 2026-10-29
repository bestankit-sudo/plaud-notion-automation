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
        print("boom: cannot find module", file=sys.stderr, flush=True)
        sys.exit(1)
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
def fake_server(tmp_path):
    script = tmp_path / "fake_mcp.py"
    script.write_text(_FAKE)

    def make(mode: str = "ok", files: list[dict] | None = None) -> PlaudClient:
        data = tmp_path / "files.json"
        data.write_text(json.dumps(files or []))
        return PlaudClient([sys.executable, str(script), mode, str(data)], timeout=20)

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
