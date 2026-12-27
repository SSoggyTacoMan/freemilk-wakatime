# freemilk-wakatime

Send Hackatime/WakaTime heartbeats for [FreeMilk](https://freemilk.app) agent activity.

FreeMilk does not fire editor hooks, so this watcher polls the per-chat state files in `~/Library/Application Support/FreeMilk/PCChats` every 30 seconds and sends `ai coding` heartbeats for the files the agent reads or edits in active chats. Heartbeats are attributed to the chat's project and to the `freemilk` editor, so the time shows up in Hackatime as AI coding.

It does not replay old sessions: when the watcher first sees a chat, it marks the chat's existing tool calls as already seen.

## Requirements

- macOS
- Python 3 (uses only the standard library)
- A WakaTime-compatible CLI at `~/.wakatime/wakatime-cli`
  ([hackatime-cli](https://github.com/hackclub/hackatime-cli) or
  [wakatime-cli](https://github.com/wakatime/wakatime-cli))
- `~/.wakatime.cfg` with your API key, pointing at Hackatime:

  ```ini
  [settings]
  api_url = https://hackatime.hackclub.com/api/hackatime/v1
  api_key = your-api-key
  ```

## Install

```sh
git clone https://github.com/SSoggyTacoMan/freemilk-wakatime.git
cd freemilk-wakatime
./install.sh
```

`install.sh` copies the watcher to `~/.wakatime/freemilk-wakatime.py` and installs a
LaunchAgent (`com.freemilk.wakatime`) that runs it every 30 seconds.

## How it works

- For each chat under `~/Library/Application Support/FreeMilk/PCChats`, the watcher
  reads the base64 `messagesData` checkpoint in `resumable.json`.
- New tool calls with successful results are inspected: `create_file`, `modify_file`,
  `download_file`, `delete_file`, and `move_file` produce write heartbeats; `read_file`
  produces a read heartbeat.
- One heartbeat is sent per batch (the latest write, or the latest read if there is no
  write). If no file was touched, a `FreeMilk` app heartbeat is sent instead.
- A chat is considered active only when `resumable.json` changed in the last 5 minutes.
  `resumable.json` names the project folder and scratchpad, and the recent
  `conversationHistory` transcript is scanned when those details are missing from the
  checkpoint.
- Heartbeats are rate-limited to one per entity per 30 seconds.
- When no CLI is available or the send fails, the tool call is left unseen and retried on
  the next cycle.

State is written to `~/.wakatime/freemilk-wakatime-state.json`; activity is logged to
`~/.wakatime/freemilk-wakatime.log`.

## Uninstall

```sh
launchctl bootout "gui/$(id -u)/com.freemilk.wakatime" 2>/dev/null || true
rm ~/Library/LaunchAgents/com.freemilk.wakatime.plist
rm ~/.wakatime/freemilk-wakatime.py
```
