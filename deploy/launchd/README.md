# Automation (launchd)

Runs the Plaud → Notion pipeline hands-free on this Mac.

`com.plaudautomation.plist` runs `worker/scripts/sync_and_reconcile.py`
**every 30 min and at login**. On a sleeping Mac, launchd defers the interval and
fires on wake — so the same job is also the boot/wake **catch-up**: it lists your
recordings in Plaud, then reconciles anything new into Notion.

## Prerequisites

The worker reads Plaud through Plaud's official MCP connector (`@plaud-ai/mcp`),
so it needs:

- **Node.js** — `brew install node`. The plist puts `/opt/homebrew/bin` on PATH so
  launchd finds `node` and `npx`. `npx` downloads the connector once; from then on
  the worker starts that copy with `node` directly and keeps `npx` as the fallback.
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
- **Plaud unreachable** (no network, Plaud down, a Mac too busy to start the
  connector): the run tries the listing three times, then logs `plaud
  unreachable, will try again next run` and exits. It is not a crash and does not
  alert — unless it happens three runs in a row, when Telegram gets one "can't
  reach Plaud" message. The next run that works resets the count.
- **"Processed" note (off by default)**: put `PLAUD_NOTIFY_PROCESSED=1` in
  `worker/.env` and each newly processed recording sends one Telegram line,
  `✅ Plaud meeting processed: <title>` plus the link to its Notion page. This is
  the only alert that sends a meeting title; the failure alerts send the
  recording id and the error, nothing else. Re-publishes after a speaker rename
  do not send it.
- **ffmpeg** is checked before each recording. The worker prefers the
  self-contained build from the `imageio-ffmpeg` package (in
  `requirements-ml.txt`): it links only macOS system libraries, so nothing
  `brew` does can break it. Without that package it uses the one on PATH, and if
  that is missing or won't start (a `brew upgrade` can leave it without a
  library) it uses another install that does (`ffmpeg` / `ffmpeg-full` under
  `/opt/homebrew/opt`). Either switch logs `ffmpeg: now using …`.
- The job runs under `caffeinate -i`, so the Mac won't idle-sleep while a run is
  in progress (a long Hindi recording can take 2+ hours). Closing the lid still
  sleeps the Mac; the run picks up where it left off on wake.
