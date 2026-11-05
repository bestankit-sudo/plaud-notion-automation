# Automation (launchd)

Runs the Plaud → Notion pipeline hands-free on this Mac.

`com.plaudautomation.plist` runs `worker/scripts/sync_and_reconcile.py`
**every 30 min and at login**. On a sleeping Mac, launchd defers the interval and
fires on wake — so the same job is also the boot/wake **catch-up**: it lists your
recordings in Plaud, then reconciles anything new into Notion.

## Prerequisites

The worker reads Plaud through Plaud's official MCP connector (`npx
@plaud-ai/mcp`), so it needs:

- **Node.js** — `brew install node`. The plist puts `/opt/homebrew/bin` on PATH so
  launchd finds `npx`.
- **A Plaud login** — once, in a browser:

  ```sh
  cd worker && PYTHONPATH=src .venv/bin/python scripts/plaud_login.py
  ```

  Click **Authorize** on the Plaud page it opens. The setup wizard's
  **Connect Plaud** step does the same. `--check` reports whether the login is
  still live.

The login is kept in `~/.plaud/` and lasts about a week between uses. If it lapses,
the run fails with a Telegram alert saying so; log in again, then kick the job.

## Install

```sh
cp deploy/launchd/com.plaudautomation.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.plaudautomation.plist
tail -f worker/state/automation.log
```

To stop / reload:

```sh
launchctl unload ~/Library/LaunchAgents/com.plaudautomation.plist
```

## Notes

- The reconciler is ledger-idempotent — re-runs never duplicate Notion pages.
- The job runs under `caffeinate -i`, so the Mac won't idle-sleep while a run is
  in progress (a long Hindi recording can take 2+ hours). Closing the lid still
  sleeps the Mac; the run picks up where it left off on wake.
