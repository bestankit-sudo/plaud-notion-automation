"""Log the worker in to Plaud, or check that it still is.

The worker reads recordings through Plaud's MCP server, which logs in by browser
OAuth: this opens Plaud's consent page and waits for you to click Authorize. The
login is kept in ~/.plaud/tokens-mcp.json (shared with Claude Code's Plaud
connector). When it lapses the scheduled run fails with a "Plaud login expired"
alert -- run this, then re-run the job.

    PYTHONPATH=src .venv/bin/python scripts/plaud_login.py           # log in
    PYTHONPATH=src .venv/bin/python scripts/plaud_login.py --check   # exit 0 iff logged in

The setup wizard's Connect Plaud step runs the same two commands.
"""

from __future__ import annotations

import argparse
import sys

from plaud_worker.plaud import PlaudAuthError, PlaudClient, PlaudError

# Long enough to find the browser tab and click Authorize.
LOGIN_TIMEOUT_S = 300


def _whoami(c: PlaudClient) -> str:
    u = c.current_user()
    return u.get("email") or u.get("nickname") or u.get("id") or "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only report whether the login is live")
    args = ap.parse_args()

    if args.check:
        try:
            with PlaudClient(timeout=30) as c:
                print(f"connected as {_whoami(c)}")
            return 0
        except PlaudAuthError:
            print("not logged in")
            return 1
        except PlaudError as e:
            print(f"could not reach Plaud: {e}")
            return 2

    print("Opening Plaud in your browser — click Authorize there.", flush=True)
    try:
        with PlaudClient(timeout=LOGIN_TIMEOUT_S) as c:
            print(c.login(), flush=True)
            print(f"connected as {_whoami(c)}")
    except PlaudError as e:
        print(f"Plaud login failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
